#import "AudioGuard.h"

BOOL GenieQueueAudio(AVAudioEngine *engine, AVAudioPlayerNode *player, AVAudioPCMBuffer *buffer) {
    @try {
        if (!engine.isRunning || player.engine != engine) return NO;
        if (!player.isPlaying) [player play];
        [player scheduleBuffer:buffer completionHandler:nil];
        return YES;
    } @catch (NSException *exception) {
        // Never retry the buffer: the output route and playback position are unknown.
        return NO;
    }
}
