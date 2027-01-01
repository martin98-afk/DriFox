// 由宿主传入有界的 PCM，既不打开麦克风，也不请求下载任何语言包。
import AVFoundation
import Foundation
import Speech

func audio() -> AVAudioPCMBuffer {
    let args = CommandLine.arguments
    guard args.count == 5, let rate = Int(args[3]), let channels = UInt32(args[4]),
          [16000, 44100, 48000].contains(rate), channels == 1 || channels == 2,
          let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: Double(rate),
                                     channels: channels, interleaved: true)
    else { exit(64) }
    let bytes = FileHandle.standardInput.readDataToEndOfFile()
    let stride = 2 * Int(channels)
    guard !bytes.isEmpty, bytes.count % stride == 0, bytes.count <= rate * stride * 65,
          let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(bytes.count / stride)),
          let samples = buffer.int16ChannelData?[0]
    else { exit(64) }
    buffer.frameLength = buffer.frameCapacity
    bytes.copyBytes(to: UnsafeMutableRawBufferPointer(start: samples, count: bytes.count))
    if rate == 16000 && channels == 1 { return buffer }
    // 部分 USB 麦克风只支持 44.1/48 kHz 或双声道。转为听写模型需要的 16 kHz 单声道。
    guard let mono = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000,
                                   channels: 1, interleaved: false),
          let converter = AVAudioConverter(from: format, to: mono),
          let converted = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity:
              AVAudioFrameCount(ceil(Double(buffer.frameLength) * 16000 / Double(rate))) + 512)
    else { exit(65) }
    var supplied = false
    var error: NSError?
    let status = converter.convert(to: converted, error: &error) { _, flag in
        if supplied {
            flag.pointee = .endOfStream
            return nil
        }
        supplied = true
        flag.pointee = .haveData
        return buffer
    }
    guard status != .error, error == nil, converted.frameLength > 0 else { exit(65) }
    return converted
}

@available(macOS 26, *)
func recognize<Module: SpeechModule>(
    _ module: Module, _ convert: @escaping @Sendable (Module.Result) -> String
) async throws -> String {
    let analyzer = SpeechAnalyzer(modules: [module])
    let buffer = audio()
    let inputs = AsyncStream<AnalyzerInput> { stream in
        stream.yield(AnalyzerInput(buffer: buffer))
        stream.finish()
    }
    try await analyzer.start(inputSequence: inputs)
    async let finish: Void = analyzer.finalizeAndFinishThroughEndOfInput()
    var text = ""
    for try await part in module.results {
        if part.isFinal { text += convert(part) }
    }
    try await finish
    return text
}

@available(macOS 26, *)
func transcribe() async throws -> String {
    let args = CommandLine.arguments
    guard args.count >= 3, args[1] == "--check" || args[1] == "--pcm" else { exit(64) }
    let installed = await SpeechTranscriber.installedLocales
    let dictation = await DictationTranscriber.installedLocales
    let preferred = args[2] == "system" ? Locale.current : Locale(identifier: args[2])
    let available = (installed + dictation).filter {
        $0.language.languageCode == preferred.language.languageCode
    }
    guard let locale = available.first(where: { $0.region == preferred.region })
        ?? (args[2] == "system" ? available.first : nil) else { exit(69) }
    if args[1] == "--check" { return locale.identifier }
    if installed.contains(locale) {
        let module = SpeechTranscriber(locale: locale, preset: .transcription)
        return try await recognize(module) { String($0.text.characters) }
    }
    let module = DictationTranscriber(locale: locale, preset: .longDictation)
    return try await recognize(module) { String($0.text.characters) }
}

guard #available(macOS 26, *) else { exit(69) }
do {
    print(try await transcribe())
} catch {
    exit(65)
}
