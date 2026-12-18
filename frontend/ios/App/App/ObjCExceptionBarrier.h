#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// Turn an Objective-C exception into a Swift error.
///
/// Swift has no `@catch`. An NSException raised inside a framework call
/// unwinds straight past Swift's error handling and aborts the process, and
/// the crash report keeps the stack but throws away the exception's `reason` —
/// which is the one sentence that says what was actually wrong.
///
/// HealthKit raises for an authorization request naming a type it will not
/// share. That took this app down repeatedly, and each time the only way to
/// learn which type was at fault was to guess, ship, and read the next crash
/// log. Twice the guess was wrong.
///
/// Wrapping the call means a bad request comes back as an error carrying
/// HealthKit's own explanation, instead of killing the app.
@interface ObjCExceptionBarrier : NSObject

/// Runs `block`. Returns YES if it completed, or NO with `error` describing the
/// exception. The block is called synchronously and does not escape.
+ (BOOL)perform:(NS_NOESCAPE dispatch_block_t)block
          error:(NSError *_Nullable *_Nullable)error;

@end

NS_ASSUME_NONNULL_END
