#import <AVFAudio/AVFAudio.h>

// AVAudioPlayerNode can raise NSException if the HAL stops the engine during play.
// Keep exception unwinding inside Objective-C, away from Swift frames.
BOOL GenieQueueAudio(AVAudioEngine * _Nonnull engine, AVAudioPlayerNode * _Nonnull player,
                     AVAudioPCMBuffer * _Nonnull buffer);
