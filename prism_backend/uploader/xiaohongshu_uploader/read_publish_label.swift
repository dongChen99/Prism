// Local recognition only. Do not write editor screenshots to disk.
import Foundation
import Vision

let image = FileHandle.standardInput.readDataToEndOfFile()
let request = VNRecognizeTextRequest()
request.recognitionLanguages = ["zh-Hans"]
request.recognitionLevel = .accurate
try VNImageRequestHandler(data: image).perform([request])
let points = (request.results ?? []).compactMap { entry -> [Double]? in
    guard let best = entry.topCandidates(1).first, best.confidence > 0.55,
          best.string.filter({ !$0.isWhitespace }) == "发布" else { return nil }
    return [entry.boundingBox.midX, 1 - entry.boundingBox.midY]
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: points))
