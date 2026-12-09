import AVFoundation
import vorbis

/// Ogg Vorbis through Xiph's libvorbisfile, reading an `HTTPRangeSource` through
/// callbacks. As with `OpusFileDecoder`, opening reads the headers and the last page, and
/// a seek bisects the file by granule position.
///
/// Output is at the file's rate and channel count (mono or stereo; more channels are
/// refused, as `WebMOpusDecoder` does). In a chained file a link with other channels
/// keeps the output's (missing ones silent); one with another rate ends with an error.
nonisolated final class VorbisFileDecoder: PCMDecoder, @unchecked Sendable {
    let format: AVAudioFormat
    /// The whole file's length, in seconds.
    let duration: Double

    private let cursor: RangeCursor
    private let file = UnsafeMutablePointer<OggVorbis_File>.allocate(capacity: 1)
    private let total: Int64
    private var atEnd = false

    init(source: HTTPRangeSource) throws {
        cursor = RangeCursor(source: source)
        let callbacks = ov_callbacks(
            read_func: { buffer, size, count, stream in
                guard let read = RangeCursor.from(stream).read(into: buffer!, count: size * count) else {
                    errno = EIO  // libvorbisfile tells a failure from the end by errno
                    return 0
                }
                return read / max(size, 1)
            },
            seek_func: { stream, offset, whence in
                RangeCursor.from(stream).seek(offset, whence: whence) ? 0 : -1
            },
            close_func: nil,
            tell_func: { stream in Int(RangeCursor.from(stream).position) })
        let status = ov_open_callbacks(cursor.pointer, file, nil, 0, callbacks)
        guard status == 0 else {
            // A failed open has cleared the file already.
            file.deallocate()
            throw cursor.error(status, "Opening the Vorbis file")
        }
        total = ov_pcm_total(file, -1)
        guard total >= 0, let info = ov_info(file, -1)?.pointee else {
            ov_clear(file)
            file.deallocate()
            throw DecoderError("Reading the Vorbis file’s length failed")
        }
        guard info.channels == 1 || info.channels == 2 else {
            ov_clear(file)
            file.deallocate()
            throw DecoderError("Vorbis with \(info.channels) channels")
        }
        format = AVAudioFormat(
            commonFormat: .pcmFormatFloat32, sampleRate: Double(info.rate),
            channels: AVAudioChannelCount(info.channels), interleaved: false)!
        duration = Double(total) / format.sampleRate
    }

    deinit {
        ov_clear(file)
        file.deallocate()
    }

    func seek(to seconds: Double) throws -> Double {
        let target = Int64((seconds.isFinite ? max(seconds, 0) : 0) * format.sampleRate)
        atEnd = target >= total
        if atEnd { return duration }
        let status = ov_pcm_seek(file, target)
        guard status == 0 else { throw cursor.error(status, "Seeking") }
        return Double(ov_pcm_tell(file)) / format.sampleRate
    }

    func read(into buffer: AVAudioPCMBuffer) throws {
        buffer.frameLength = 0
        guard !atEnd, let output = buffer.floatChannelData else { return }
        let channels = Int(format.channelCount)
        var filled = 0
        var holes = 0
        while filled < Int(buffer.frameCapacity) {
            var pcm: UnsafeMutablePointer<UnsafeMutablePointer<Float>?>?
            var link: Int32 = 0
            let frames = ov_read_float(file, &pcm, Int32(Int(buffer.frameCapacity) - filled), &link)
            if frames == OV_HOLE, holes < 16 {  // a gap in the data: carry on after it
                holes += 1
                continue
            }
            guard frames >= 0 else { throw cursor.error(Int32(frames), "Decoding") }
            if frames == 0 {
                atEnd = true
                break
            }
            guard let info = ov_info(file, link)?.pointee, Double(info.rate) == format.sampleRate, let pcm else {
                throw DecoderError("A chained Vorbis stream changes its sample rate")
            }
            for channel in 0..<channels {
                let destination = output[channel] + filled
                if channel < Int(info.channels), let samples = pcm[channel] {
                    destination.update(from: samples, count: frames)
                } else {
                    destination.update(repeating: 0, count: frames)
                }
            }
            filled += frames
        }
        buffer.frameLength = AVAudioFrameCount(filled)
    }
}
