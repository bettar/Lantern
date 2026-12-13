#import "AppDelegate.h"
#import <Security/Security.h>
#import <arpa/inet.h>

static NSString *const HostKey = @"host";
static NSString *const PortKey = @"port";
static NSString *const KeychainAccount = @"lantern-token";

static NSMutableDictionary *TokenQuery(void) {
    return [@{(__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
              (__bridge id)kSecAttrService: @"Lantern",
              (__bridge id)kSecAttrAccount: KeychainAccount} mutableCopy];
}

static NSString *ReadToken(void) {
    NSMutableDictionary *query = TokenQuery();
    query[(__bridge id)kSecReturnData] = @YES;
    CFTypeRef result = NULL;
    if (SecItemCopyMatching((__bridge CFDictionaryRef)query, &result) != errSecSuccess) return @"";
    NSData *data = CFBridgingRelease(result);
    return [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
}

static BOOL SaveToken(NSString *token) {
    NSMutableDictionary *query = TokenQuery();
    NSData *data = [token dataUsingEncoding:NSUTF8StringEncoding];
    OSStatus status = SecItemUpdate((__bridge CFDictionaryRef)query,
                                    (__bridge CFDictionaryRef)@{(__bridge id)kSecValueData: data});
    if (status == errSecItemNotFound) {
        query[(__bridge id)kSecValueData] = data;
        query[(__bridge id)kSecAttrAccessible] = (__bridge id)kSecAttrAccessibleWhenUnlockedThisDeviceOnly;
        status = SecItemAdd((__bridge CFDictionaryRef)query, NULL);
    }
    return status == errSecSuccess;
}

static BOOL ValidHost(NSString *host) {
    struct in_addr address;
    if (inet_pton(AF_INET, host.UTF8String, &address) == 1) {
        uint32_t ip = ntohl(address.s_addr);
        return (ip >> 24) == 10 || (ip >> 20) == 0xAC1 ||
               (ip >> 16) == 0xC0A8 || (ip >> 16) == 0xA9FE;
    }
    NSString *lower = host.lowercaseString;
    if (![lower hasSuffix:@".local"] || lower.length <= 6 || lower.length > 253) return NO;
    NSArray<NSString *> *parts = [lower componentsSeparatedByString:@"."];
    NSCharacterSet *invalid = [[NSCharacterSet characterSetWithCharactersInString:@"abcdefghijklmnopqrstuvwxyz0123456789-"] invertedSet];
    for (NSString *part in parts) {
        if (part.length == 0 || part.length > 63 || [part hasPrefix:@"-"] || [part hasSuffix:@"-"] ||
            [part rangeOfCharacterFromSet:invalid].location != NSNotFound) return NO;
    }
    return YES;
}

@interface SetupController : UIViewController
@end

@interface MainController : UIViewController
@end

@interface SceneDelegate : UIResponder <UIWindowSceneDelegate>
@property (strong, nonatomic) UIWindow *window;
@end

@implementation MainController {
    UIStackView *_buttons;
    UILabel *_status;
    BOOL _busy;
    NSUInteger _generation;
    NSArray<NSDictionary *> *_knownCommands;
}

- (void)viewDidLoad {
    [super viewDidLoad];
    self.title = @"Lantern";
    self.view.backgroundColor = UIColor.systemBackgroundColor;
    self.navigationItem.rightBarButtonItem = [[UIBarButtonItem alloc] initWithTitle:@"Setup" style:UIBarButtonItemStylePlain target:self action:@selector(showSetup)];
    self.navigationItem.leftBarButtonItem = [[UIBarButtonItem alloc] initWithBarButtonSystemItem:UIBarButtonSystemItemRefresh target:self action:@selector(refresh)];
    UIScrollView *scroll = [UIScrollView new];
    scroll.translatesAutoresizingMaskIntoConstraints = NO;
    [self.view addSubview:scroll];
    _buttons = [UIStackView new];
    _buttons.axis = UILayoutConstraintAxisVertical;
    _buttons.spacing = 12;
    _buttons.translatesAutoresizingMaskIntoConstraints = NO;
    [scroll addSubview:_buttons];
    _status = [UILabel new];
    _status.numberOfLines = 0;
    _status.textAlignment = NSTextAlignmentCenter;
    _status.font = [UIFont preferredFontForTextStyle:UIFontTextStyleSubheadline];
    [_buttons addArrangedSubview:_status];
    NSMutableArray *defaults = [NSMutableArray array];
    for (NSInteger n = 1; n <= 8; n++) {
        [defaults addObject:@{@"id": [NSString stringWithFormat:@"command_%ld", (long)n],
                              @"label": n == 1 ? @"Light On" : (n == 2 ? @"Camera On" : (n == 3 ? @"Stats" : (n == 4 ? @"Power off" : [NSString stringWithFormat:@"Command %ld", (long)n])))}];
    }
    _knownCommands = defaults;
    [NSLayoutConstraint activateConstraints:@[
        [scroll.leadingAnchor constraintEqualToAnchor:self.view.safeAreaLayoutGuide.leadingAnchor],
        [scroll.trailingAnchor constraintEqualToAnchor:self.view.safeAreaLayoutGuide.trailingAnchor],
        [scroll.topAnchor constraintEqualToAnchor:self.view.safeAreaLayoutGuide.topAnchor],
        [scroll.bottomAnchor constraintEqualToAnchor:self.view.safeAreaLayoutGuide.bottomAnchor],
        [_buttons.leadingAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.leadingAnchor constant:20],
        [_buttons.trailingAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.trailingAnchor constant:-20],
        [_buttons.topAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.topAnchor constant:20],
        [_buttons.bottomAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.bottomAnchor constant:-20],
        [_buttons.widthAnchor constraintEqualToAnchor:scroll.frameLayoutGuide.widthAnchor constant:-40]
    ]];
}

- (void)viewWillAppear:(BOOL)animated {
    [super viewWillAppear:animated];
    [self refresh];
}

- (void)showSetup {
    [self.navigationController pushViewController:[SetupController new] animated:YES];
}

- (void)requestPath:(NSString *)path body:(NSDictionary *)body completion:(void (^)(NSDictionary *, NSString *))completion {
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    NSString *host = [defaults stringForKey:HostKey] ?: @"";
    NSInteger port = [defaults integerForKey:PortKey];
    NSString *token = ReadToken();
    if (!ValidHost(host) || port < 1 || port > 65535 || token.length == 0) {
        completion(nil, @"Open Setup and enter the Pi address, port and token.");
        return;
    }
    NSURLComponents *components = [NSURLComponents new];
    components.scheme = @"http";
    components.host = host;
    components.port = @(port);
    components.path = path;
    NSTimeInterval timeout = [body[@"id"] isEqualToString:@"command_3"] ? 70 : 10;
    NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:components.URL cachePolicy:NSURLRequestReloadIgnoringLocalCacheData timeoutInterval:timeout];
    [request setValue:[@"Bearer " stringByAppendingString:token] forHTTPHeaderField:@"Authorization"];
    if (body) {
        request.HTTPMethod = @"POST";
        request.HTTPBody = [NSJSONSerialization dataWithJSONObject:body options:0 error:nil];
        [request setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
    }
    [[[NSURLSession sharedSession] dataTaskWithRequest:request completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
        NSString *message = nil;
        NSDictionary *json = nil;
        if (error) {
            message = error.localizedDescription;
        } else {
            id value = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
            if ([value isKindOfClass:NSDictionary.class]) json = value;
            NSInteger status = [(NSHTTPURLResponse *)response statusCode];
            if (status < 200 || status >= 300) {
                message = [json[@"error"] isKindOfClass:NSString.class] ? json[@"error"] : [NSString stringWithFormat:@"Server returned HTTP %ld.", (long)status];
            } else if (!json) {
                message = @"Invalid response from the Pi.";
            }
        }
        dispatch_async(dispatch_get_main_queue(), ^{ completion(json, message); });
    }] resume];
}

- (void)showCommands:(NSArray<NSDictionary *> *)commands enabled:(BOOL)enabled {
    for (UIView *view in _buttons.arrangedSubviews.copy) {
        if (view != _status) { [_buttons removeArrangedSubview:view]; [view removeFromSuperview]; }
    }
    for (NSDictionary *command in commands) {
        UIButton *button = [UIButton buttonWithType:UIButtonTypeSystem];
        UIButtonConfiguration *configuration = [UIButtonConfiguration filledButtonConfiguration];
        configuration.title = command[@"label"];
        button.configuration = configuration;
        button.accessibilityIdentifier = command[@"id"];
        button.enabled = enabled && ![command[@"available"] isEqual:@NO];
        button.titleLabel.numberOfLines = 0;
        [button.heightAnchor constraintGreaterThanOrEqualToConstant:64].active = YES;
        [button addTarget:self action:@selector(commandTapped:) forControlEvents:UIControlEventTouchUpInside];
        [_buttons addArrangedSubview:button];
    }
}

- (void)refresh {
    NSUInteger generation = ++_generation;
    _busy = NO;
    [self showCommands:_knownCommands enabled:NO];
    _status.text = @"Connecting…";
    [self requestPath:@"/commands" body:nil completion:^(NSDictionary *response, NSString *error) {
        if (generation != self->_generation) return;
        id commands = response[@"commands"];
        if (error || ![commands isKindOfClass:NSArray.class]) {
            self->_status.text = error ?: @"Invalid command list from the Pi.";
            return;
        }
        for (id command in commands) {
            if (![command isKindOfClass:NSDictionary.class] || ![command[@"id"] isKindOfClass:NSString.class] ||
                ![command[@"label"] isKindOfClass:NSString.class] || ![command[@"id"] length]) {
                self->_status.text = @"Invalid command list from the Pi.";
                return;
            }
        }
        self->_knownCommands = [commands copy];
        [self showCommands:self->_knownCommands enabled:YES];
        self->_status.text = [commands count] ? @"Connected" : @"No commands configured on the Pi.";
        for (NSDictionary *command in commands) {
            if ([command[@"id"] isEqualToString:@"command_2"] && [command[@"available"] isEqual:@NO]) {
                self->_status.text = @"Connected. Camera unavailable; check Motion on the Pi and refresh.";
            }
        }
    }];
}

- (void)commandTapped:(UIButton *)sender {
    if (_busy) return;
    if (![sender.accessibilityIdentifier isEqualToString:@"command_4"]) {
        [self sendCommand:sender];
        return;
    }
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:@"Power off the Pi?"
                                                                   message:@"The Pi will shut down and disconnect."
                                                            preferredStyle:UIAlertControllerStyleAlert];
    [alert addAction:[UIAlertAction actionWithTitle:@"Cancel" style:UIAlertActionStyleCancel handler:nil]];
    [alert addAction:[UIAlertAction actionWithTitle:@"Power off" style:UIAlertActionStyleDestructive handler:^(UIAlertAction *action) {
        [self sendCommand:sender];
    }]];
    [self presentViewController:alert animated:YES completion:nil];
}

- (void)sendCommand:(UIButton *)sender {
    if (_busy) return;
    NSString *commandID = sender.accessibilityIdentifier;
    NSMutableDictionary *body = [@{@"id": commandID} mutableCopy];
    BOOL isStateful = [commandID isEqualToString:@"command_1"] || [commandID isEqualToString:@"command_2"];
    if (isStateful) {
        NSDictionary *current = nil;
        for (NSDictionary *command in _knownCommands) {
            if ([command[@"id"] isEqualToString:commandID]) { current = command; break; }
        }
        id desired = current[@"on"];
        if (!desired || CFGetTypeID((__bridge CFTypeRef)desired) != CFBooleanGetTypeID()) {
            _status.text = @"The Pi did not report the device state. Update the Pi server and refresh.";
            return;
        }
        body[@"on"] = desired;
    }
    _busy = YES;
    self.navigationItem.leftBarButtonItem.enabled = NO;
    self.navigationItem.rightBarButtonItem.enabled = NO;
    NSUInteger generation = _generation;
    for (UIView *view in _buttons.arrangedSubviews) if ([view isKindOfClass:UIButton.class]) ((UIButton *)view).enabled = NO;
    _status.text = @"Sending…";
    [self requestPath:@"/command" body:body completion:^(NSDictionary *response, NSString *error) {
        if (generation != self->_generation) return;
        self->_busy = NO;
        self.navigationItem.leftBarButtonItem.enabled = YES;
        self.navigationItem.rightBarButtonItem.enabled = YES;
        if (error || ![response[@"ok"] isEqual:@YES]) {
            if ([commandID isEqualToString:@"command_4"]) {
                self->_status.text = [NSString stringWithFormat:@"%@ The Pi may be shutting down; check it before retrying.", error ?: @"Invalid response from the Pi."];
            } else {
                self->_status.text = [NSString stringWithFormat:@"%@ Refresh to synchronize before trying again.", error ?: @"Invalid response from the Pi."];
            }
            return;
        }
        if ([commandID isEqualToString:@"command_4"]) {
            self->_status.text = @"Power-off request accepted. The Pi may disconnect.";
            return;
        }
        if (isStateful) {
            id updated = response[@"command"];
            id on = [updated isKindOfClass:NSDictionary.class] ? updated[@"on"] : nil;
            if (![updated isKindOfClass:NSDictionary.class] || ![updated[@"id"] isEqual:commandID] ||
                ![updated[@"label"] isKindOfClass:NSString.class] || !on ||
                CFGetTypeID((__bridge CFTypeRef)on) != CFBooleanGetTypeID()) {
                self->_status.text = @"Invalid device state from the Pi. Refresh to synchronize.";
                return;
            }
            NSMutableArray *commands = [self->_knownCommands mutableCopy];
            for (NSUInteger i = 0; i < commands.count; i++) {
                if ([commands[i][@"id"] isEqualToString:commandID]) { commands[i] = updated; break; }
            }
            self->_knownCommands = commands;
        }
        [self showCommands:self->_knownCommands enabled:YES];
        self->_status.text = @"Command completed.";
    }];
}
@end

@implementation SetupController {
    UITextField *_host;
    UITextField *_port;
    UITextField *_token;
}

- (UITextField *)field:(NSString *)placeholder value:(NSString *)value {
    UITextField *field = [UITextField new];
    field.placeholder = placeholder;
    field.text = value;
    field.borderStyle = UITextBorderStyleRoundedRect;
    field.autocapitalizationType = UITextAutocapitalizationTypeNone;
    field.autocorrectionType = UITextAutocorrectionTypeNo;
    [field.heightAnchor constraintGreaterThanOrEqualToConstant:48].active = YES;
    return field;
}

- (void)viewDidLoad {
    [super viewDidLoad];
    self.title = @"Setup";
    self.view.backgroundColor = UIColor.systemBackgroundColor;
    self.navigationItem.rightBarButtonItem = [[UIBarButtonItem alloc] initWithBarButtonSystemItem:UIBarButtonSystemItemSave target:self action:@selector(save)];
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    _host = [self field:@"Pi address (e.g. 192.168.1.20)" value:[defaults stringForKey:HostKey]];
    NSInteger port = [defaults integerForKey:PortKey];
    _port = [self field:@"Port" value:port ? [NSString stringWithFormat:@"%ld", (long)port] : @"8765"];
    _port.keyboardType = UIKeyboardTypeNumberPad;
    _token = [self field:@"Shared token" value:ReadToken()];
    _token.secureTextEntry = YES;
    UILabel *help = [UILabel new];
    help.text = @"Use a private IPv4 address or a .local hostname. The same token must be set on the Pi.";
    help.numberOfLines = 0;
    help.font = [UIFont preferredFontForTextStyle:UIFontTextStyleFootnote];
    UIStackView *stack = [[UIStackView alloc] initWithArrangedSubviews:@[_host, _port, _token, help]];
    stack.axis = UILayoutConstraintAxisVertical;
    stack.spacing = 14;
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    [self.view addSubview:stack];
    [NSLayoutConstraint activateConstraints:@[
        [stack.leadingAnchor constraintEqualToAnchor:self.view.safeAreaLayoutGuide.leadingAnchor constant:20],
        [stack.trailingAnchor constraintEqualToAnchor:self.view.safeAreaLayoutGuide.trailingAnchor constant:-20],
        [stack.topAnchor constraintEqualToAnchor:self.view.safeAreaLayoutGuide.topAnchor constant:24]
    ]];
}

- (void)save {
    NSString *host = [_host.text stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    NSString *portText = _port.text ?: @"";
    NSCharacterSet *nonDigits = NSCharacterSet.decimalDigitCharacterSet.invertedSet;
    NSInteger port = portText.integerValue;
    NSString *token = _token.text ?: @"";
    NSCharacterSet *invalidToken = [[NSCharacterSet characterSetWithRange:NSMakeRange(33, 94)] invertedSet];
    if (!ValidHost(host) || !portText.length || [portText rangeOfCharacterFromSet:nonDigits].location != NSNotFound ||
        port < 1 || port > 65535 || !token.length || [token rangeOfCharacterFromSet:invalidToken].location != NSNotFound) {
        [self showError:@"Enter a private IPv4 address or .local hostname, a port from 1 to 65535, and a nonempty ASCII token without spaces."];
        return;
    }
    if (!SaveToken(token)) { [self showError:@"Could not save the token in Keychain."]; return; }
    [NSUserDefaults.standardUserDefaults setObject:host forKey:HostKey];
    [NSUserDefaults.standardUserDefaults setInteger:port forKey:PortKey];
    [self.navigationController popViewControllerAnimated:YES];
}

- (void)showError:(NSString *)message {
    UIAlertController *alert = [UIAlertController alertControllerWithTitle:@"Setup" message:message preferredStyle:UIAlertControllerStyleAlert];
    [alert addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
    [self presentViewController:alert animated:YES completion:nil];
}
@end

@implementation AppDelegate
@end

@implementation SceneDelegate
- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session options:(UISceneConnectionOptions *)connectionOptions {
    if (![scene isKindOfClass:UIWindowScene.class]) return;
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.rootViewController = [[UINavigationController alloc] initWithRootViewController:[MainController new]];
    [self.window makeKeyAndVisible];
}
@end
