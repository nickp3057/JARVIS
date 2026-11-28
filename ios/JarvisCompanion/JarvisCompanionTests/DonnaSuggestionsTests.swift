import XCTest
@testable import JarvisCompanion

final class DonnaSuggestionsTests: XCTestCase {
    func testQuotedLinesBecomeCopyableReplies() {
        let text = """
        She's hurt you didn't text back, not mad.
        "hey sorry, today got away from me"
        1. “want to call later?”
        - "my bad!! 😅"
        Pick whichever sounds like you.
        """
        XCTAssertEqual(DonnaSuggestions.parts(text), [
            .prose("She's hurt you didn't text back, not mad."),
            .reply("hey sorry, today got away from me"),
            .reply("want to call later?"),
            .reply("my bad!! 😅"),
            .prose("Pick whichever sounds like you."),
        ])
        XCTAssertTrue(DonnaSuggestions.has(text))
    }

    func testOrdinaryAnswersStayPlain() {
        XCTAssertFalse(DonnaSuggestions.has("That sounds hard. What happened after?"))
        XCTAssertFalse(DonnaSuggestions.has("She said \"fine\" but I don't think she meant it."))
        XCTAssertFalse(DonnaSuggestions.has("\"\""))
    }
}
