// Run with clang against the same AudioGuard.o as the App. No devices or permissions required.
#import <Foundation/Foundation.h>
#import "AudioGuard.h"

@interface FakeRoute : NSObject
@property BOOL failPlay;
@property BOOL failQueue;
@property NSUInteger enqueued;
@end

@implementation FakeRoute
- (BOOL)isRunning { return YES; }
- (BOOL)isPlaying { return NO; }
- (id)engine { return self; }
- (void)play {
    if (self.failPlay) [NSException raise:NSInternalInconsistencyException format:@"route disappeared"];
}
- (void)scheduleBuffer:(id)buffer completionHandler:(id)handler {
    if (self.failQueue) [NSException raise:NSInternalInconsistencyException format:@"player disconnected"];
    self.enqueued++;
}
@end

int main(void) {
    @autoreleasepool {
        FakeRoute *route = [FakeRoute new], *other = [FakeRoute new];
        for (int i = 0; i < 1000; i++) {
            route.failPlay = YES;
            if (GenieQueueAudio((id)route, (id)route, (id)route)) return 1;
            route.failPlay = NO;
            if (GenieQueueAudio((id)other, (id)route, (id)route)) return 2;
            route.failQueue = YES;
            if (GenieQueueAudio((id)route, (id)route, (id)route)) return 3;
            route.failQueue = NO;
            if (!GenieQueueAudio((id)route, (id)route, (id)route)) return 4;
        }
        if (route.enqueued != 1000) return 5;
        puts("1000 audio guard cycles passed");
    }
}
