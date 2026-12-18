#import "ObjCExceptionBarrier.h"

NSString *const ObjCExceptionBarrierDomain = @"com.example.autome.ObjCException";

@implementation ObjCExceptionBarrier

+ (BOOL)perform:(NS_NOESCAPE dispatch_block_t)block
          error:(NSError *_Nullable *_Nullable)error {
    @try {
        block();
        return YES;
    } @catch (NSException *exception) {
        if (error != NULL) {
            // `reason` is the useful half — "Sharing of <type> is not
            // allowed" — and it is exactly what a crash report omits.
            NSString *description = exception.reason.length > 0
                ? [NSString stringWithFormat:@"%@: %@", exception.name, exception.reason]
                : exception.name;
            *error = [NSError errorWithDomain:ObjCExceptionBarrierDomain
                                         code:1
                                     userInfo:@{
                NSLocalizedDescriptionKey: description ?: @"Objective-C exception",
                @"ExceptionName": exception.name ?: @"",
                @"ExceptionReason": exception.reason ?: @"",
            }];
        }
        return NO;
    }
}

@end
