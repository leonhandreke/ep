import AVFoundation
import opus

/// Ogg Opus through Xiph's libopusfile, reading an `HTTPRangeSource` through callbacks.
/// Opening reads the headers (with any cover art embedded in the tags) and the last page
/// (for the length); a seek bisects the file by its pages' granule positions, reading a
/// few blocks of even a long file. AudioToolbox, used before, walked every page of the
/// file first.
///
/// Output is 48 kHz (Opus always decodes at 48 kHz), mono for a mono file and stereo
/// otherwise. Decoding goes through `op_read_float_stereo`, which downmixes surround to
/// stereo and copies mono to both sides; a mono output takes the mean of the two.
/// Positions count from the first audible sample (libopusfile drops the pre-skip and
/// applies the output gain). A chained file (several streams one after the other) plays
/// through, whatever channels each link holds.
nonisolated final class OpusFileDecoder: PCMDecoder, @unchecked Sendable {
    static let sampleRate = 48_000.0

    let format: AVAudioFormat
    /// The whole file's length, in seconds.
    let duration: Double

    private let cursor: RangeCursor
    private let file: OpaquePointer
    private let total: Int64
    private var scratch: [Float] = []
    private var atEnd = false

    init(source: HTTPRangeSource) throws {
        cursor = RangeCursor(source: source)
        var callbacks = OpusFileCallbacks(
            read: { stream, buffer, count in
                RangeCursor.from(stream).read(into: buffer!, count: Int(count)).map(Int32.init) ?? -1
            },
            seek: { stream, offset, whence in
                RangeCursor.from(stream).seek(offset, whence: whence) ? 0 : -1
            },
            tell: { stream in RangeCursor.from(stream).position },
            close: nil)
        var status: Int32 = 0
        guard let file = op_open_callbacks(cursor.pointer, &callbacks, nil, 0, &status) else {
            throw cursor.error(status, "Opening the Opus file")
        }
        self.file = file
        total = op_pcm_total(file, -1)
        guard total >= 0 else {
            op_free(file)
            throw cursor.error(Int32(truncatingIfNeeded: total), "Reading the Opus file’s length")
        }
        duration = Double(total) / Self.sampleRate
        let channels: AVAudioChannelCount = op_channel_count(file, -1) == 1 ? 1 : 2
        format = AVAudioFormat(
            commonFormat: .pcmFormatFloat32, sampleRate: Self.sampleRate, channels: channels, interleaved: false)!
    }

    deinit { op_free(file) }

    func seek(to seconds: Double) throws -> Double {
        let target = Int64((seconds.isFinite ? max(seconds, 0) : 0) * Self.sampleRate)
        // libopusfile refuses a position at or past the end: there is nothing left to read.
        atEnd = target >= total
        if atEnd { return duration }
        let status = op_pcm_seek(file, target)
        guard status == 0 else { throw cursor.error(status, "Seeking") }
        return Double(op_pcm_tell(file)) / Self.sampleRate
    }

    func read(into buffer: AVAudioPCMBuffer) throws {
        buffer.frameLength = 0
        guard !atEnd, let output = buffer.floatChannelData else { return }
        let channels = Int(format.channelCount)
        var filled = 0
        var holes = 0
        while filled < Int(buffer.frameCapacity) {
            // Always two values a frame, whatever the link holds (no more frames than
            // asked for, which `op_read_float` does not promise with a link's channels).
            let wanted = Int(buffer.frameCapacity) - filled
            if scratch.count < wanted * 2 { scratch = [Float](repeating: 0, count: wanted * 2) }
            let frames = scratch.withUnsafeMutableBufferPointer {
                op_read_float_stereo(file, $0.baseAddress, Int32(wanted * 2))
            }
            if frames == OP_HOLE, holes < 16 {  // a gap in the data: carry on after it
                holes += 1
                continue
            }
            guard frames >= 0 else { throw cursor.error(frames, "Decoding") }
            if frames == 0 {
                atEnd = true
                break
            }
            if channels == 2 {
                let left = output[0] + filled
                let right = output[1] + filled
                for frame in 0..<Int(frames) {
                    left[frame] = scratch[2 * frame]
                    right[frame] = scratch[2 * frame + 1]
                }
            } else {
                let mono = output[0] + filled
                for frame in 0..<Int(frames) { mono[frame] = (scratch[2 * frame] + scratch[2 * frame + 1]) / 2 }
            }
            filled += Int(frames)
        }
        buffer.frameLength = AVAudioFrameCount(filled)
    }
}
