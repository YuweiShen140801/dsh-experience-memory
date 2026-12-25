import Foundation
import NaturalLanguage

let input = try JSONDecoder().decode([String].self, from: FileHandle.standardInput.readDataToEndOfFile())
guard let encoder = NLEmbedding.sentenceEmbedding(for: .simplifiedChinese) else {
    FileHandle.standardError.write(Data("Chinese sentence embedding unavailable\n".utf8))
    exit(2)
}
struct Output: Encodable {
    let revision: Int
    let dimension: Int
    let vectors: [[Double]?]
}
let output = Output(revision: encoder.revision, dimension: encoder.dimension,
                    vectors: input.map { encoder.vector(for: $0) })
FileHandle.standardOutput.write(try JSONEncoder().encode(output))
