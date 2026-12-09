import AVFoundation

/// Decodes a file to PCM for `DecodingEngine`: 32-bit float, deinterleaved, at the file's
/// own rate and channel count (`format`).
nonisolated protocol PCMDecoder: AnyObject {
    var format: AVAudioFormat { get }
    /// Positions decoding at `seconds`; returns where decoding really starts.
    func seek(to seconds: Double) throws -> Double
    /// Fills `buffer` (up to its capacity); a `frameLength` of 0 means the end.
    func read(into buffer: AVAudioPCMBuffer) throws
}

nonisolated struct DecoderError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

/// The codec of an Ogg file, from its first page: the first packet of an Ogg Opus stream
/// starts with "OpusHead", that of an Ogg Vorbis stream with "\u{1}vorbis". The server's
/// media type says only `audio/ogg`.
nonisolated enum OggCodec: Equatable {
    case opus, vorbis

    init(source: HTTPRangeSource) throws {
        // The first page's header is 27 bytes and up to 255 lacing values; the first block
        // is already in the cache (`HTTPRangeSource.open`).
        let head = try source.read(at: 0, count: 27 + 255 + 8)
        guard head.starts(with: Data("OggS".utf8)), head.count > 27 else { throw DecoderError("Not an Ogg file") }
        let packet = head.dropFirst(27 + Int(head[head.startIndex + 26]))
        if packet.starts(with: Data("OpusHead".utf8)) {
            self = .opus
        } else if packet.starts(with: Data("\u{1}vorbis".utf8)) {
            self = .vorbis
        } else {
            throw DecoderError("Unsupported codec in Ogg")
        }
    }

    /// The decoder for this codec.
    func decoder(source: HTTPRangeSource) throws -> any PCMDecoder {
        switch self {
        case .opus: try OpusFileDecoder(source: source)
        case .vorbis: try VorbisFileDecoder(source: source)
        }
    }
}

/// A file position over an `HTTPRangeSource` for libopusfile's and libvorbisfile's
/// read/seek/tell callbacks (C, so through an unretained pointer: the decoder keeps it).
/// A failed read keeps its error, which the decoder throws in place of the library's code,
/// so a cancelled source still reads as `HTTPRangeSource.Failure.cancelled`.
nonisolated final class RangeCursor {
    let source: HTTPRangeSource
    private(set) var position: Int64 = 0
    var failure: (any Error)?

    init(source: HTTPRangeSource) { self.source = source }

    var pointer: UnsafeMutableRawPointer { Unmanaged.passUnretained(self).toOpaque() }

    static func from(_ pointer: UnsafeMutableRawPointer?) -> RangeCursor {
        Unmanaged<RangeCursor>.fromOpaque(pointer!).takeUnretainedValue()
    }

    /// Copies up to `count` bytes to `buffer` and moves on; nil on failure.
    func read(into buffer: UnsafeMutableRawPointer, count: Int) -> Int? {
        do {
            let data = try source.read(at: position, count: count)
            data.copyBytes(to: buffer.assumingMemoryBound(to: UInt8.self), count: data.count)
            position += Int64(data.count)
            return data.count
        } catch {
            failure = error
            return nil
        }
    }

    /// `fseek` semantics; false for a position before the start.
    func seek(_ offset: Int64, whence: Int32) -> Bool {
        let base: Int64
        switch whence {
        case SEEK_SET: base = 0
        case SEEK_CUR: base = position
        case SEEK_END: base = source.size
        default: return false
        }
        guard base + offset >= 0 else { return false }
        position = base + offset
        return true
    }

    /// The error to throw for a library's failure `code` from `what`.
    func error(_ code: Int32, _ what: String) -> any Error {
        defer { failure = nil }
        return failure ?? DecoderError("\(what) failed (\(code))")
    }
}
