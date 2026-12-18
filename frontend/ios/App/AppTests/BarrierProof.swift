import Foundation

var failures = 0
func check(_ name: String, _ cond: Bool) {
    print(cond ? "  ok   \(name)" : "  FAIL \(name)")
    if !cond { failures += 1 }
}

// 1. An NSException raised inside the block becomes a Swift error rather than
//    killing the process. If the barrier does not work, this file aborts here
//    and nothing below prints.
var caught: String?
do {
    try ObjCExceptionBarrier.perform {
        NSException(name: .invalidArgumentException,
                    reason: "Sharing of HKCorrelationTypeIdentifierFood is not allowed",
                    userInfo: nil).raise()
    }
    check("exception was caught", false)
} catch {
    caught = error.localizedDescription
    check("exception was caught", true)
}

// 2. The reason survives — this is the half a crash report throws away, and
//    the whole reason for doing this rather than reading more crash logs.
check("the reason is preserved",
      caught?.contains("Sharing of HKCorrelationTypeIdentifierFood is not allowed") == true)
print("      → \(caught ?? "nil")")

// 3. A block that does not raise reports success and still runs.
var ran = false
do {
    try ObjCExceptionBarrier.perform { ran = true }
    check("a clean block runs and returns", ran)
} catch {
    check("a clean block runs and returns", false)
}

// 4. The process is still alive to say so.
check("still running after catching", true)
print(failures == 0 ? "\u{1B}[32mall passed\u{1B}[0m" : "\u{1B}[31m\(failures) failed\u{1B}[0m")
exit(failures == 0 ? 0 : 1)
