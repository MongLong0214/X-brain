// Reads text from images with the macOS Vision framework, entirely on this machine.
// usage: ocr <image>...   prints one JSON object per image: {"path", "lines": [[text, confidence], ...]}
import Foundation
import Vision

for path in CommandLine.arguments.dropFirst() {
  let request = VNRecognizeTextRequest()
  request.recognitionLevel = .accurate
  request.usesLanguageCorrection = true
  request.recognitionLanguages = ["ko-KR", "en-US", "ja-JP", "zh-Hans"]
  var lines: [[Any]] = []
  do {
    try VNImageRequestHandler(url: URL(fileURLWithPath: path), options: [:]).perform([request])
    for found in request.results ?? [] {
      if let best = found.topCandidates(1).first { lines.append([best.string, Double(best.confidence)]) }
    }
  } catch {}
  if let data = try? JSONSerialization.data(withJSONObject: ["path": path, "lines": lines]) {
    print(String(decoding: data, as: UTF8.self))
  }
}
