#import <UIKit/UIKit.h>
#import <QuartzCore/CAEAGLLayer.h>
#import <OpenGLES/EAGL.h>
#import <OpenGLES/ES3/gl.h>

#include "renderer.h"

@interface TriangleView : UIView
@end

@implementation TriangleView {
    EAGLContext *_context;
    GLuint _framebuffer;
    GLuint _colorRenderbuffer;
    NSInteger _clicks;
    UILabel *_statusLabel;
}

+ (Class)layerClass
{
    return [CAEAGLLayer class];
}

- (instancetype)initWithFrame:(CGRect)frame
{
    self = [super initWithFrame:frame];
    if (!self)
        return nil;

    self.contentScaleFactor = UIScreen.mainScreen.scale;
    self.accessibilityTraits = UIAccessibilityTraitButton;
    self.accessibilityLabel = @"Triangle background";

    CAEAGLLayer *layer = (CAEAGLLayer *)self.layer;
    layer.opaque = YES;
    layer.contentsScale = self.contentScaleFactor;
    layer.drawableProperties = @{
        kEAGLDrawablePropertyRetainedBacking: @NO,
        kEAGLDrawablePropertyColorFormat: kEAGLColorFormatRGBA8,
    };

    _context = [[EAGLContext alloc] initWithAPI:kEAGLRenderingAPIOpenGLES3];
    if (!_context || ![EAGLContext setCurrentContext:_context])
        return nil;

    glGenFramebuffers(1, &_framebuffer);
    glGenRenderbuffers(1, &_colorRenderbuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, _framebuffer);
    glBindRenderbuffer(GL_RENDERBUFFER, _colorRenderbuffer);
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0,
                              GL_RENDERBUFFER, _colorRenderbuffer);

    if (renderer_init() != 0)
        return nil;

    _statusLabel = [[UILabel alloc] initWithFrame:CGRectZero];
    _statusLabel.textColor = UIColor.whiteColor;
    _statusLabel.backgroundColor = [UIColor colorWithWhite:0 alpha:0.45];
    _statusLabel.font = [UIFont monospacedSystemFontOfSize:17
                                                   weight:UIFontWeightSemibold];
    _statusLabel.textAlignment = NSTextAlignmentCenter;
    _statusLabel.layer.cornerRadius = 8;
    _statusLabel.layer.masksToBounds = YES;
    [self addSubview:_statusLabel];
    [self updateStatus];
    return self;
}

- (void)dealloc
{
    [EAGLContext setCurrentContext:_context];
    if (_colorRenderbuffer)
        glDeleteRenderbuffers(1, &_colorRenderbuffer);
    if (_framebuffer)
        glDeleteFramebuffers(1, &_framebuffer);
    if (EAGLContext.currentContext == _context)
        [EAGLContext setCurrentContext:nil];
}

- (void)updateStatus
{
    NSInteger background = _clicks % RENDERER_NUM_BG;
    NSString *name = [NSString stringWithUTF8String:renderer_bg_names[background]];
    _statusLabel.text = [NSString stringWithFormat:@"taps=%ld  bg=%@",
                         (long)_clicks, name];
    self.accessibilityValue = _statusLabel.text;
}

- (void)layoutSubviews
{
    [super layoutSubviews];
    [EAGLContext setCurrentContext:_context];
    glBindRenderbuffer(GL_RENDERBUFFER, _colorRenderbuffer);
    [_context renderbufferStorage:GL_RENDERBUFFER
                     fromDrawable:(CAEAGLLayer *)self.layer];

    CGFloat width = MIN(self.bounds.size.width - 32, 340);
    _statusLabel.frame = CGRectMake((self.bounds.size.width - width) / 2,
                                    self.safeAreaInsets.top + 16, width, 44);
    [self drawFrame];
}

- (void)drawFrame
{
    [EAGLContext setCurrentContext:_context];
    glBindFramebuffer(GL_FRAMEBUFFER, _framebuffer);
    glBindRenderbuffer(GL_RENDERBUFFER, _colorRenderbuffer);

    GLint width = 0;
    GLint height = 0;
    glGetRenderbufferParameteriv(GL_RENDERBUFFER, GL_RENDERBUFFER_WIDTH, &width);
    glGetRenderbufferParameteriv(GL_RENDERBUFFER, GL_RENDERBUFFER_HEIGHT, &height);
    if (width <= 0 || height <= 0)
        return;

    renderer_draw(width, height, (int)(_clicks % RENDERER_NUM_BG));
    [_context presentRenderbuffer:GL_RENDERBUFFER];
}

- (void)touchesEnded:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event
{
    [super touchesEnded:touches withEvent:event];
    _clicks++;
    [self updateStatus];
    [self drawFrame];
}

- (BOOL)accessibilityActivate
{
    _clicks++;
    [self updateStatus];
    [self drawFrame];
    return YES;
}

@end

@interface TriangleViewController : UIViewController
@end

@implementation TriangleViewController

- (void)loadView
{
    self.view = [[TriangleView alloc] initWithFrame:UIScreen.mainScreen.bounds];
}

- (BOOL)prefersStatusBarHidden
{
    return YES;
}

@end


@interface TriangleAppDelegate : UIResponder <UIApplicationDelegate>
@property(nonatomic, strong) UIWindow *window;
@end

@implementation TriangleAppDelegate

- (BOOL)application:(UIApplication *)application
        didFinishLaunchingWithOptions:(NSDictionary *)launchOptions
{
    (void)application;
    (void)launchOptions;
    self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
    self.window.rootViewController = [[TriangleViewController alloc] init];
    [self.window makeKeyAndVisible];
    return YES;
}

@end

int main(int argc, char *argv[])
{
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil,
                                 NSStringFromClass(TriangleAppDelegate.class));
    }
}
