//
//  Swift sees Objective-C headers imported here.
//
//  Added for ObjCExceptionBarrier — see that header for why. The build setting
//  that points at this file is applied by scripts/sync-ios-sources.rb rather
//  than living only in the checked-in project file, because `npx cap sync ios`
//  rewrites the project and a silently dropped bridging header would fail the
//  build in a way that reads as unrelated.
//
#import "ObjCExceptionBarrier.h"
