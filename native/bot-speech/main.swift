// 一次只读取 Bot 提交的临时 WAV。仅使用系统已安装的语言，不开麦、不下载模型。
import AVFoundation
import Foundation
import Speech

@available(macOS 26, *)
func recognize<Module: SpeechModule>(
    _ module: Module, _ file: AVAudioFile, _ convert: @escaping @Sendable (Module.Result) -> String
) async throws -> String {
    let analyzer = SpeechAnalyzer(modules: [module])
    let output = Task {
        var result = ""
        for try await part in module.results {
            result += convert(part)
        }
        return result
    }
    do {
        try await analyzer.start(inputAudioFile: file, finishAfterFile: true)
        return try await output.value
    } catch {
        output.cancel()
        throw error
    }
}

@available(macOS 26, *)
func transcribe(_ file: AVAudioFile) async throws -> String {
    let installed = await SpeechTranscriber.installedLocales
    let dictation = await DictationTranscriber.installedLocales
    let preferred = Locale.current
    let language = preferred.language.languageCode
    let available = (installed + dictation).filter { $0.language.languageCode == language }
    guard let locale = available.first(where: { $0.region == preferred.region })
        ?? available.first(where: { $0.language.script == preferred.language.script })
        ?? available.first else { exit(69) }
    if installed.contains(locale) {
        let module = SpeechTranscriber(locale: locale, preset: .transcription)
        return try await recognize(module, file) { String($0.text.characters) }
    }
    let module = DictationTranscriber(locale: locale, preset: .longDictation)
    return try await recognize(module, file) { String($0.text.characters) }
}

guard CommandLine.arguments.count == 2 else { exit(64) }
guard #available(macOS 26, *) else { exit(69) }
do {
    let file = try AVAudioFile(forReading: URL(fileURLWithPath: CommandLine.arguments[1]))
    print(try await transcribe(file))
} catch {
    exit(65)
}
