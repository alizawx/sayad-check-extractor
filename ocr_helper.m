#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#import <CoreGraphics/CoreGraphics.h>
#import <CoreText/CoreText.h>
#import <ImageIO/ImageIO.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static CGImageRef LoadCGImageWithOrientation(NSURL *url, int *outOrientation) {
    CGImageSourceRef src = CGImageSourceCreateWithURL((__bridge CFURLRef)url, NULL);
    if (!src) return NULL;
    if (outOrientation) {
        *outOrientation = 1;
        CFDictionaryRef props = CGImageSourceCopyPropertiesAtIndex(src, 0, NULL);
        if (props) {
            CFNumberRef ori = (CFNumberRef)CFDictionaryGetValue(props, kCGImagePropertyOrientation);
            if (ori) {
                int val = 1;
                CFNumberGetValue(ori, kCFNumberIntType, &val);
                *outOrientation = val;
            }
            CFRelease(props);
        }
    }
    NSDictionary *opts = @{ (id)kCGImageSourceShouldCache: @NO };
    CGImageRef orig = CGImageSourceCreateImageAtIndex(src, 0, (__bridge CFDictionaryRef)opts);
    CFRelease(src);
    return orig;
}

// Load image from URL and apply EXIF orientation transform so returned CGImage is always upright.
static CGImageRef CreateUprightCGImage(NSURL *url, size_t maxDimLimit) {
    int orientation = 1;
    CGImageRef orig = LoadCGImageWithOrientation(url, &orientation);
    if (!orig) return NULL;

    size_t srcW = CGImageGetWidth(orig);
    size_t srcH = CGImageGetHeight(orig);
    BOOL swapAxes = (orientation >= 5 && orientation <= 8);
    size_t uprightW = swapAxes ? srcH : srcW;
    size_t uprightH = swapAxes ? srcW : srcH;

    double scale = 1.0;
    size_t maxDim = (uprightW > uprightH) ? uprightW : uprightH;
    if (maxDimLimit > 0 && maxDim > maxDimLimit) {
        scale = (double)maxDimLimit / (double)maxDim;
    }
    if (orientation == 1 && scale == 1.0) {
        return orig;
    }

    size_t outW = (size_t)llround((double)uprightW * scale);
    size_t outH = (size_t)llround((double)uprightH * scale);
    if (outW < 1) outW = 1;
    if (outH < 1) outH = 1;

    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(
        NULL, outW, outH, 8, outW * 4, cs,
        kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
    );
    CGColorSpaceRelease(cs);
    if (!ctx) return orig;

    CGContextSetInterpolationQuality(ctx, kCGInterpolationHigh);
    CGAffineTransform tx = CGAffineTransformIdentity;
    double w = (double)outW;
    double h = (double)outH;
    switch (orientation) {
        case 2: tx = CGAffineTransformMakeTranslation(w, 0); tx = CGAffineTransformScale(tx, -1, 1); break;
        case 3: tx = CGAffineTransformMakeTranslation(w, h); tx = CGAffineTransformRotate(tx, M_PI); break;
        case 4: tx = CGAffineTransformMakeTranslation(0, h); tx = CGAffineTransformScale(tx, 1, -1); break;
        case 5: tx = CGAffineTransformMakeTranslation(w, h); tx = CGAffineTransformRotate(tx, -M_PI_2); tx = CGAffineTransformScale(tx, -1, 1); break;
        case 6: tx = CGAffineTransformMakeTranslation(0, h); tx = CGAffineTransformRotate(tx, -M_PI_2); break;
        case 7: tx = CGAffineTransformMakeScale(-1, 1); tx = CGAffineTransformRotate(tx, -M_PI_2); break;
        case 8: tx = CGAffineTransformMakeTranslation(w, 0); tx = CGAffineTransformRotate(tx, M_PI_2); break;
        default: break;
    }
    CGContextConcatCTM(ctx, tx);
    CGRect drawRect = swapAxes ? CGRectMake(0, 0, h, w) : CGRectMake(0, 0, w, h);
    CGContextDrawImage(ctx, drawRect, orig);
    CGImageRelease(orig);
    CGImageRef upright = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    return upright;
}

// Lightweight CPU preprocessing: EXIF orientation fix, optional resize (max 2200px), and mild contrast boost.
static int PreprocessImageToJPEG(NSString *inPath, NSString *outPath, double contrastFactor) {
    NSURL *url = [NSURL fileURLWithPath:inPath];
    CGImageRef upright = CreateUprightCGImage(url, 2200);
    if (!upright) return 1;

    size_t outW = CGImageGetWidth(upright);
    size_t outH = CGImageGetHeight(upright);
    uint8_t *rgba = (uint8_t *)calloc(outW * outH * 4, 1);
    if (!rgba) {
        CGImageRelease(upright);
        return 2;
    }
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(
        rgba, outW, outH, 8, outW * 4, cs,
        kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
    );
    if (!ctx) {
        CGColorSpaceRelease(cs);
        free(rgba);
        CGImageRelease(upright);
        return 2;
    }
    CGContextDrawImage(ctx, CGRectMake(0, 0, outW, outH), upright);
    CGImageRelease(upright);

    uint8_t lut[256];
    for (int i = 0; i < 256; i++) {
        double v = (((double)i - 128.0) * contrastFactor) + 128.0 + 3.0;
        if (v < 0.0) v = 0.0;
        if (v > 255.0) v = 255.0;
        lut[i] = (uint8_t)llround(v);
    }
    size_t totalPixels = outW * outH;
    for (size_t i = 0; i < totalPixels; i++) {
        size_t p = i * 4;
        rgba[p]     = lut[rgba[p]];
        rgba[p + 1] = lut[rgba[p + 1]];
        rgba[p + 2] = lut[rgba[p + 2]];
    }

    CGImageRef processed = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    CGColorSpaceRelease(cs);
    free(rgba);
    if (!processed) return 3;

    NSURL *outURL = [NSURL fileURLWithPath:outPath];
    CGImageDestinationRef dest = CGImageDestinationCreateWithURL(
        (__bridge CFURLRef)outURL,
        (__bridge CFStringRef)UTTypeJPEG.identifier,
        1,
        NULL
    );
    if (!dest) {
        CGImageRelease(processed);
        return 4;
    }
    NSDictionary *destOpts = @{ (__bridge NSString *)kCGImageDestinationLossyCompressionQuality: @0.90 };
    CGImageDestinationAddImage(dest, processed, (__bridge CFDictionaryRef)destOpts);
    BOOL saved = CGImageDestinationFinalize(dest);
    CFRelease(dest);
    CGImageRelease(processed);
    return saved ? 0 : 5;
}

static CGImageRef CreateUpscaledCGImageIfSmall(CGImageRef orig) {
    size_t w = CGImageGetWidth(orig);
    size_t h = CGImageGetHeight(orig);
    if (w >= 1800) {
        CGImageRetain(orig);
        return orig;
    }
    size_t scale = (w < 900) ? 3 : 2;
    size_t nw = w * scale;
    size_t nh = h * scale;
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(
        NULL, nw, nh, 8, nw * 4, cs,
        kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
    );
    CGColorSpaceRelease(cs);
    if (!ctx) {
        CGImageRetain(orig);
        return orig;
    }
    CGContextSetInterpolationQuality(ctx, kCGInterpolationHigh);
    CGContextDrawImage(ctx, CGRectMake(0, 0, nw, nh), orig);
    CGImageRef scaled = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    return scaled;
}

// Extract Red channel or Luminance into a grayscale buffer.
static uint8_t *CreateChannelGrayBuffer(CGImageRef img, size_t outW, size_t outH, BOOL useLuminance) {
    size_t bufSize = outW * outH * 4;
    uint8_t *rgba = (uint8_t *)calloc(bufSize, 1);
    if (!rgba) return NULL;
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(
        rgba, outW, outH, 8, outW * 4, cs,
        kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
    );
    CGColorSpaceRelease(cs);
    if (!ctx) {
        free(rgba);
        return NULL;
    }
    CGContextSetInterpolationQuality(ctx, kCGInterpolationHigh);
    CGContextDrawImage(ctx, CGRectMake(0, 0, outW, outH), img);
    CGContextRelease(ctx);

    uint8_t *gray = (uint8_t *)malloc(outW * outH);
    if (!gray) {
        free(rgba);
        return NULL;
    }
    for (size_t i = 0; i < outW * outH; i++) {
        if (useLuminance) {
            gray[i] = (uint8_t)(0.299 * rgba[i * 4] + 0.587 * rgba[i * 4 + 1] + 0.114 * rgba[i * 4 + 2]);
        } else {
            gray[i] = rgba[i * 4]; // Red channel erases pink/orange check security patterns
        }
    }
    free(rgba);
    return gray;
}

static uint8_t *CreateRedChannelGrayBuffer(CGImageRef img, size_t outW, size_t outH) {
    return CreateChannelGrayBuffer(img, outW, outH, NO);
}

static CGImageRef CreateCGImageFromGray(const uint8_t *gray, size_t w, size_t h, double contrast) {
    uint8_t *adj = (uint8_t *)malloc(w * h);
    if (!adj) return NULL;
    for (size_t i = 0; i < w * h; i++) {
        double v = ((double)gray[i] - 128.0) * contrast + 128.0;
        if (v < 0.0) v = 0.0;
        if (v > 255.0) v = 255.0;
        adj[i] = (uint8_t)v;
    }
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceGray();
    CGDataProviderRef prov = CGDataProviderCreateWithData(NULL, adj, w * h, NULL);
    CGImageRef cg = CGImageCreate(w, h, 8, 8, w, cs, kCGBitmapByteOrderDefault, prov, NULL, false, kCGRenderingIntentDefault);
    CGDataProviderRelease(prov);
    CGColorSpaceRelease(cs);
    // Note: CGDataProvider without release callback won't free adj until we copy via CGBitmapContext
    CGContextRef ctx = CGBitmapContextCreate(NULL, w, h, 8, w, CGColorSpaceCreateDeviceGray(), kCGBitmapByteOrderDefault);
    CGImageRef finalImg = NULL;
    if (ctx && cg) {
        CGContextDrawImage(ctx, CGRectMake(0, 0, w, h), cg);
        finalImg = CGBitmapContextCreateImage(ctx);
    }
    if (ctx) CGContextRelease(ctx);
    if (cg) CGImageRelease(cg);
    free(adj);
    return finalImg;
}

typedef struct {
    NSString *payload;
    NSString *symbology;
    CGRect topDownBox; // normalized 0..1 top-down
} DetectedBarcode;

static NSArray<NSDictionary *> *RunBarcodeOnCGImage(CGImageRef img) {
    VNImageRequestHandler *h = [[VNImageRequestHandler alloc] initWithCGImage:img options:@{}];
    VNDetectBarcodesRequest *req = [[VNDetectBarcodesRequest alloc] init];
    NSError *err = nil;
    if (![h performRequests:@[req] error:&err]) return @[];
    NSMutableArray *out = [NSMutableArray array];
    for (VNBarcodeObservation *b in req.results) {
        if (!b.payloadStringValue) continue;
        CGRect bb = b.boundingBox;
        double topY = 1.0 - (bb.origin.y + bb.size.height);
        [out addObject:@{
            @"symbology": b.symbology ?: @"",
            @"payload": b.payloadStringValue,
            @"box": @{
                @"x": @(bb.origin.x),
                @"y": @(topY),
                @"w": @(bb.size.width),
                @"h": @(bb.size.height)
            }
        }];
    }
    return out;
}

static NSArray<NSDictionary *> *DetectBarcodesInTiles(CGImageRef fullGrayImg, size_t dw, size_t dh) {
    NSMutableArray *collected = [NSMutableArray array];
    const int cols = 3, rows = 2;
    for (int r = 0; r < rows; r++) {
        for (int c = 0; c < cols; c++) {
            double tx0 = fmax(0.0, (double)c / cols - 0.08);
            double ty0 = fmax(0.0, (double)r / rows - 0.08);
            double tx1 = fmin(1.0, (double)(c + 1) / cols + 0.08);
            double ty1 = fmin(1.0, (double)(r + 1) / rows + 0.08);
            CGRect cropRect = CGRectMake(tx0 * dw, ty0 * dh, (tx1 - tx0) * dw, (ty1 - ty0) * dh);
            CGImageRef tile = CGImageCreateWithImageInRect(fullGrayImg, cropRect);
            if (!tile) continue;
            CGImageRef upTile = CreateUpscaledCGImageIfSmall(tile);
            CGImageRelease(tile);
            if (!upTile) continue;
            NSArray *tileRes = RunBarcodeOnCGImage(upTile);
            CGImageRelease(upTile);
            if (tileRes.count > 0) {
                for (NSDictionary *item in tileRes) {
                    NSDictionary *tb = item[@"box"];
                    double gx = tx0 + [tb[@"x"] doubleValue] * (tx1 - tx0);
                    double gy = ty0 + [tb[@"y"] doubleValue] * (ty1 - ty0);
                    double gw = [tb[@"w"] doubleValue] * (tx1 - tx0);
                    double gh = [tb[@"h"] doubleValue] * (ty1 - ty0);
                    [collected addObject:@{
                        @"symbology": item[@"symbology"],
                        @"payload": item[@"payload"],
                        @"box": @{@"x": @(gx), @"y": @(gy), @"w": @(gw), @"h": @(gh)}
                    }];
                }
                return collected;
            }
        }
    }
    return @[];
}

static NSArray<NSDictionary *> *DetectBarcodesRobustly(CGImageRef orig) {
    // Pass 1: original image
    NSArray *res = RunBarcodeOnCGImage(orig);
    if (res.count > 0) return res;

    size_t w = CGImageGetWidth(orig);
    size_t h = CGImageGetHeight(orig);
    size_t dw = (w < 1200) ? w * 2 : w;
    size_t dh = (w < 1200) ? h * 2 : h;

    for (int chMode = 0; chMode < 2; chMode++) {
        uint8_t *gray = CreateChannelGrayBuffer(orig, dw, dh, chMode == 1);
        if (!gray) continue;
        CGImageRef enhFull = CreateCGImageFromGray(gray, dw, dh, 2.3);
        free(gray);
        if (!enhFull) continue;
        res = RunBarcodeOnCGImage(enhFull);
        if (res.count > 0) {
            CGImageRelease(enhFull);
            return res;
        }
        res = DetectBarcodesInTiles(enhFull, dw, dh);
        CGImageRelease(enhFull);
        if (res.count > 0) return res;
    }
    return @[];
}

// --- Self-Calibrated Persian Digit OCR on QR-guided ROI ---

#define TMPL_W 20
#define TMPL_H 24
#define MAX_CCS 512

typedef struct {
    int minX, minY, maxX, maxY;
    int area;
    double cx, cy;
    int w, h;
    float vec[TMPL_W * TMPL_H];
} GlyphCC;

typedef struct {
    char label; // '0'..'9', '/', '-'
    float vec[TMPL_W * TMPL_H];
} DigitTemplate;

static void NormalizeCCBitmap(const uint8_t *bin, int imgW, int imgH, GlyphCC *cc) {
    memset(cc->vec, 0, sizeof(cc->vec));
    int bw = cc->maxX - cc->minX + 1;
    int bh = cc->maxY - cc->minY + 1;
    if (bw <= 0 || bh <= 0) return;

    // Preserve aspect ratio centered inside TMPL_W x TMPL_H
    double scale = fmin((double)(TMPL_W - 2) / bw, (double)(TMPL_H - 2) / bh);
    int dw = (int)round(bw * scale);
    int dh = (int)round(bh * scale);
    if (dw < 1) dw = 1;
    if (dh < 1) dh = 1;
    int offX = (TMPL_W - dw) / 2;
    int offY = (TMPL_H - dh) / 2;

    double normSq = 0.0;
    for (int ty = 0; ty < dh; ty++) {
        int sy = cc->minY + (int)((double)ty * bh / dh);
        if (sy > cc->maxY) sy = cc->maxY;
        for (int tx = 0; tx < dw; tx++) {
            int sx = cc->minX + (int)((double)tx * bw / dw);
            if (sx > cc->maxX) sx = cc->maxX;
            if (sx >= 0 && sx < imgW && sy >= 0 && sy < imgH && bin[sy * imgW + sx]) {
                int idx = (offY + ty) * TMPL_W + (offX + tx);
                cc->vec[idx] = 1.0f;
                normSq += 1.0;
            }
        }
    }
    if (normSq > 0.0) {
        float inv = (float)(1.0 / sqrt(normSq));
        for (int i = 0; i < TMPL_W * TMPL_H; i++) cc->vec[i] *= inv;
    }
}

static float CosineSim(const float *a, const float *b) {
    float s = 0.0f;
    for (int i = 0; i < TMPL_W * TMPL_H; i++) s += a[i] * b[i];
    return s;
}

static void AddFontTemplates(NSMutableArray *templatesData) {
    // Render canonical Persian digits ۰..۹ and '/' across multiple macOS Persian fonts
    const unichar persianChars[11] = {0x06F0, 0x06F1, 0x06F2, 0x06F3, 0x06F4, 0x06F5, 0x06F6, 0x06F7, 0x06F8, 0x06F9, '/'};
    const char labels[11] = {'0', '1', '2', '3', '4', '5', '6', '7', '8', '9', '/'};
    NSArray *fontNames = @[@"GeezaPro", @"Tahoma", @"ArialMT", @"Baghdad"];
    for (NSString *fname in fontNames) {
        CTFontRef font = CTFontCreateWithName((__bridge CFStringRef)fname, 36.0, NULL);
        if (!font) continue;
        for (int d = 0; d < 11; d++) {
            CGGlyph glyph = 0;
            if (!CTFontGetGlyphsForCharacters(font, &persianChars[d], &glyph, 1)) continue;
            int cw = 48, ch = 56;
            uint8_t *buf = (uint8_t *)calloc(cw * ch, 1);
            CGColorSpaceRef cs = CGColorSpaceCreateDeviceGray();
            CGContextRef ctx = CGBitmapContextCreate(buf, cw, ch, 8, cw, cs, kCGBitmapByteOrderDefault);
            CGColorSpaceRelease(cs);
            if (!ctx) { free(buf); continue; }
            CGContextSetGrayFillColor(ctx, 1.0, 1.0);
            CGContextFillRect(ctx, CGRectMake(0, 0, cw, ch));
            CGContextSetGrayFillColor(ctx, 0.0, 1.0);

            NSString *str = [NSString stringWithCharacters:&persianChars[d] length:1];
            NSDictionary *attrs = @{ (__bridge NSString *)kCTFontAttributeName: (__bridge id)font };
            NSAttributedString *attrStr = [[NSAttributedString alloc] initWithString:str attributes:attrs];
            CTLineRef line = CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)attrStr);
            CGContextSetTextPosition(ctx, 12.0, 16.0);
            CTLineDraw(line, ctx);
            CFRelease(line);
            CGContextRelease(ctx);

            uint8_t *bin = (uint8_t *)calloc(cw * ch, 1);
            GlyphCC cc;
            cc.minX = cw; cc.minY = ch; cc.maxX = -1; cc.maxY = -1; cc.area = 0;
            for (int y = 0; y < ch; y++) {
                for (int x = 0; x < cw; x++) {
                    if (buf[y * cw + x] < 180) {
                        bin[y * cw + x] = 1;
                        if (x < cc.minX) cc.minX = x;
                        if (x > cc.maxX) cc.maxX = x;
                        if (y < cc.minY) cc.minY = y;
                        if (y > cc.maxY) cc.maxY = y;
                        cc.area++;
                    }
                }
            }
            if (cc.area > 5) {
                NormalizeCCBitmap(bin, cw, ch, &cc);
                DigitTemplate tmpl;
                tmpl.label = labels[d];
                memcpy(tmpl.vec, cc.vec, sizeof(tmpl.vec));
                [templatesData addObject:[NSData dataWithBytes:&tmpl length:sizeof(tmpl)]];
            }
            free(bin);
            free(buf);
        }
        CFRelease(font);
    }
}

static int ComputeOtsuThreshold(const uint8_t *gray, size_t n) {
    int hist[256] = {0};
    for (size_t i = 0; i < n; i++) hist[gray[i]]++;
    double sum = 0;
    for (int t = 0; t < 256; t++) sum += t * (double)hist[t];
    double sumB = 0;
    double wB = 0;
    double maxVar = 0;
    int thresh = 128;
    for (int t = 0; t < 256; t++) {
        wB += hist[t];
        if (wB == 0) continue;
        double wF = (double)n - wB;
        if (wF == 0) break;
        sumB += t * (double)hist[t];
        double mB = sumB / wB;
        double mF = (sum - sumB) / wF;
        double varBetween = wB * wF * (mB - mF) * (mB - mF);
        if (varBetween > maxVar) {
            maxVar = varBetween;
            thresh = t;
        }
    }
    return thresh;
}

static void StripDrawnBoxLines(uint8_t *bin, int w, int h) {
    uint8_t *toClear = (uint8_t *)calloc((size_t)(w * h), 1);
    if (!toClear) return;
    int minHorizRun = (int)(w * 0.28);
    int minVertRun = (int)(h * 0.28);

    for (int y = 0; y < h; y++) {
        int run = 0;
        for (int x = 0; x <= w; x++) {
            if (x < w && bin[y * w + x]) {
                run++;
            } else {
                if (run >= minHorizRun) {
                    for (int kx = x - run; kx < x; kx++) {
                        for (int dy = -1; dy <= 1; dy++) {
                            int ny = y + dy;
                            if (ny >= 0 && ny < h) toClear[ny * w + kx] = 1;
                        }
                    }
                }
                run = 0;
            }
        }
    }
    for (int x = 0; x < w; x++) {
        int run = 0;
        for (int y = 0; y <= h; y++) {
            if (y < h && bin[y * w + x]) {
                run++;
            } else {
                if (run >= minVertRun) {
                    for (int ky = y - run; ky < y; ky++) {
                        for (int dx = -1; dx <= 1; dx++) {
                            int nx = x + dx;
                            if (nx >= 0 && nx < w) toClear[ky * w + nx] = 1;
                        }
                    }
                }
                run = 0;
            }
        }
    }
    for (int i = 0; i < w * h; i++) {
        if (toClear[i]) bin[i] = 0;
    }
    free(toClear);
}

static int ExtractConnectedComponents(const uint8_t *bin, int w, int h, GlyphCC *outCCs, int maxCCs) {
    uint8_t *vis = (uint8_t *)calloc((size_t)(w * h), 1);
    int *qx = (int *)malloc((size_t)(w * h) * sizeof(int));
    int *qy = (int *)malloc((size_t)(w * h) * sizeof(int));
    if (!vis || !qx || !qy) {
        free(vis); free(qx); free(qy);
        return 0;
    }
    int count = 0;
    for (int y = 0; y < h && count < maxCCs; y++) {
        for (int x = 0; x < w && count < maxCCs; x++) {
            if (!bin[y * w + x] || vis[y * w + x]) continue;
            int head = 0, tail = 0;
            qx[tail] = x; qy[tail] = y; tail++;
            vis[y * w + x] = 1;
            int minX = x, maxX = x, minY = y, maxY = y, area = 0;
            while (head < tail) {
                int cx = qx[head], cy = qy[head]; head++;
                area++;
                if (cx < minX) minX = cx;
                if (cx > maxX) maxX = cx;
                if (cy < minY) minY = cy;
                if (cy > maxY) maxY = cy;
                for (int dy = -1; dy <= 1; dy++) {
                    for (int dx = -1; dx <= 1; dx++) {
                        if (dx == 0 && dy == 0) continue;
                        int nx = cx + dx, ny = cy + dy;
                        if (nx >= 0 && nx < w && ny >= 0 && ny < h && bin[ny * w + nx] && !vis[ny * w + nx]) {
                            vis[ny * w + nx] = 1;
                            qx[tail] = nx; qy[tail] = ny; tail++;
                        }
                    }
                }
            }
            int bw = maxX - minX + 1;
            int bh = maxY - minY + 1;
            // Filter tiny noise specks and huge non-digit frames
            if (area >= 16 && bw >= 3 && bh >= 5 && bh <= (int)(h * 0.24) && bw <= (int)(w * 0.14)) {
                GlyphCC *cc = &outCCs[count++];
                cc->minX = minX; cc->minY = minY; cc->maxX = maxX; cc->maxY = maxY;
                cc->w = bw; cc->h = bh; cc->area = area;
                cc->cx = (minX + maxX) / 2.0;
                cc->cy = (minY + maxY) / 2.0;
                NormalizeCCBitmap(bin, w, h, cc);
            }
        }
    }
    free(vis); free(qx); free(qy);
    return count;
}

static int CmpCCByX(const void *a, const void *b) {
    const GlyphCC *ca = (const GlyphCC *)a;
    const GlyphCC *cb = (const GlyphCC *)b;
    if (ca->cx < cb->cx) return -1;
    if (ca->cx > cb->cx) return 1;
    return 0;
}

static void ParseQRSerialAndSayad(NSString *payload, NSString **outSerial, NSString **outSayad) {
    NSArray *lines = [payload componentsSeparatedByCharactersInSet:[NSCharacterSet newlineCharacterSet]];
    NSMutableArray *cleanLines = [NSMutableArray array];
    for (NSString *ln in lines) {
        NSString *t = [ln stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (t.length > 0) [cleanLines addObject:t];
    }
    NSRegularExpression *re16 = [NSRegularExpression regularExpressionWithPattern:@"^\\d{16}$" options:0 error:nil];
    NSRegularExpression *reSer = [NSRegularExpression regularExpressionWithPattern:@"^\\d{5,8}$" options:0 error:nil];
    for (NSUInteger i = 0; i < cleanLines.count; i++) {
        NSString *s = cleanLines[i];
        if ([re16 firstMatchInString:s options:0 range:NSMakeRange(0, s.length)]) {
            *outSayad = s;
            if (i > 0) {
                NSString *prev = cleanLines[i - 1];
                if ([reSer firstMatchInString:prev options:0 range:NSMakeRange(0, prev.length)]) {
                    *outSerial = prev;
                }
            }
            return;
        }
    }
}

static NSDictionary *AnalyzeSayadROI(CGImageRef orig, NSDictionary *qrBox, NSString *qrPayload, NSString *symbology) {
    size_t imgW = CGImageGetWidth(orig);
    size_t imgH = CGImageGetHeight(orig);
    double qx = [qrBox[@"x"] doubleValue];
    double qy = [qrBox[@"y"] doubleValue];
    double qw = [qrBox[@"w"] doubleValue];
    double qh = [qrBox[@"h"] doubleValue];

    BOOL isStubBarcode = [symbology containsString:@"DataMatrix"];
    double rightMult = isStubBarcode ? 5.6 : 4.05;
    double topMult = isStubBarcode ? 0.25 : 0.45;
    double botMult = isStubBarcode ? 1.85 : 1.45;

    double rx0 = fmax(0.0, qx + qw * 0.92);
    double ry0 = fmax(0.0, qy - qh * topMult);
    double rx1 = fmin(1.0, qx + qw * rightMult);
    double ry1 = fmin(1.0, qy + qh * botMult);

    CGRect cropRect = CGRectMake(rx0 * imgW, ry0 * imgH, (rx1 - rx0) * imgW, (ry1 - ry0) * imgH);
    CGImageRef roiCG = CGImageCreateWithImageInRect(orig, cropRect);
    if (!roiCG) return @{};

    size_t cw = CGImageGetWidth(roiCG);
    size_t ch = CGImageGetHeight(roiCG);
    double scale = (ch < 450) ? (450.0 / (double)ch) : 1.0;
    if (scale > 4.0) scale = 4.0;
    int rw = (int)round(cw * scale);
    int rh = (int)round(ch * scale);

    uint8_t *gray = CreateRedChannelGrayBuffer(roiCG, (size_t)rw, (size_t)rh);
    if (!gray) {
        CGImageRelease(roiCG);
        return @{};
    }

    NSString *qrSerial = nil, *qrSayad = nil;
    ParseQRSerialAndSayad(qrPayload, &qrSerial, &qrSayad);

    // Run Vision OCR on high-contrast red-channel ROI only when QR didn't already supply both IDs
    // (avoids 60s cold-start penalty on first-run QR checks; worker mode keeps Vision warm for stubs).
    NSMutableArray *roiLines = [NSMutableArray array];
    if (qrSayad.length != 16 || qrSerial.length < 5) {
        CGImageRef enhRoi = CreateCGImageFromGray(gray, (size_t)rw, (size_t)rh, 2.5);
        if (enhRoi) {
            VNImageRequestHandler *rhnd = [[VNImageRequestHandler alloc] initWithCGImage:enhRoi options:@{}];
            VNRecognizeTextRequest *tr = [[VNRecognizeTextRequest alloc] init];
            tr.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
            tr.recognitionLanguages = @[@"ar-SA", @"en-US"];
            tr.usesLanguageCorrection = NO;
            if ([rhnd performRequests:@[tr] error:nil]) {
                for (VNRecognizedTextObservation *obs in tr.results) {
                    VNRecognizedText *cand = [[obs topCandidates:1] firstObject];
                    if (!cand) continue;
                    CGRect bb = obs.boundingBox;
                    double topY = 1.0 - (bb.origin.y + bb.size.height);
                    [roiLines addObject:@{
                        @"text": cand.string ?: @"",
                        @"confidence": @(cand.confidence),
                        @"box": @{
                            @"x": @(rx0 + bb.origin.x * (rx1 - rx0)),
                            @"y": @(ry0 + topY * (ry1 - ry0)),
                            @"w": @(bb.size.width * (rx1 - rx0)),
                            @"h": @(bb.size.height * (ry1 - ry0))
                        }
                    }];
                }
            }
            CGImageRelease(enhRoi);
        }
    }

    // Binarize & strip drawn borders for Self-Calibrated Persian Digit recognition
    // For cheque stubs (DataMatrix or purple pattern), Luminance isolates ink cleanly as well as Red channel
    int thresh = ComputeOtsuThreshold(gray, (size_t)(rw * rh));
    uint8_t *bin = (uint8_t *)calloc((size_t)(rw * rh), 1);
    for (int i = 0; i < rw * rh; i++) {
        bin[i] = (gray[i] < thresh) ? 1 : 0;
    }
    free(gray);
    CGImageRelease(roiCG);

    StripDrawnBoxLines(bin, rw, rh);

    GlyphCC *ccs = (GlyphCC *)calloc(MAX_CCS, sizeof(GlyphCC));
    int numCC = ExtractConnectedComponents(bin, rw, rh, ccs, MAX_CCS);
    double qrHInRoi = qh / (ry1 - ry0);

    // Cheque Stub (`ته چک`) mode: barcode has no qrSerial (e.g. DataMatrix `SBP...`),
    // and `<series>/<serial>` sits strictly inside `[qy - 0.05*qh, qy + 0.85*qh]` to the right of barcode.
    NSString *stubSeriesSerial = @"";
    if (qrSerial.length == 0) {
        NSMutableArray *stubTemplates = [NSMutableArray array];
        AddFontTemplates(stubTemplates);

        // Sever handwriting above the printed `<series>/<serial>` line before extracting stub CCs
        int stubClipTop = (int)fmax(0.0, floor(((qy - qh * 0.11) - ry0) / (ry1 - ry0) * rh));
        int stubClipBot = (int)fmin((double)rh, ceil(((qy + qh * 0.88) - ry0) / (ry1 - ry0) * rh));
        uint8_t *stubBin = (uint8_t *)calloc((size_t)(rw * rh), 1);
        if (stubBin && stubClipBot > stubClipTop) {
            for (int y = stubClipTop; y < stubClipBot; y++) {
                memcpy(&stubBin[y * rw], &bin[y * rw], (size_t)rw);
            }
        }
        GlyphCC stubAll[256];
        int nStubAll = stubBin ? ExtractConnectedComponents(stubBin, rw, rh, stubAll, 256) : 0;
        if (stubBin) free(stubBin);

        GlyphCC stubRaw[128]; int nStubRaw = 0;
        for (int i = 0; i < nStubAll && nStubRaw < 128; i++) {
            if (stubAll[i].minX >= 6) {
                stubRaw[nStubRaw++] = stubAll[i];
            }
        }
        qsort(stubRaw, (size_t)nStubRaw, sizeof(GlyphCC), CmpCCByX);

        // Estimate stub digitH from medium-tall components
        double sHeights[128]; int nsH = 0;
        for (int i = 0; i < nStubRaw; i++) {
            if (stubRaw[i].h >= rh * 0.08 && stubRaw[i].h <= rh * 0.30) {
                sHeights[nsH++] = stubRaw[i].h;
            }
        }
        double sDigitH = (qrHInRoi * 0.35) * rh;
        if (nsH > 0) {
            for (int a = 0; a < nsH; a++) {
                for (int b = a + 1; b < nsH; b++) {
                    if (sHeights[b] < sHeights[a]) { double t = sHeights[a]; sHeights[a] = sHeights[b]; sHeights[b] = t; }
                }
            }
            sDigitH = sHeights[nsH / 2];
        }

        // Decode with 4-font Persian templates
        NSMutableString *stubBuf = [NSMutableString string];
        for (int i = 0; i < nStubRaw; i++) {
            GlyphCC *g = &stubRaw[i];
            if (g->h < sDigitH * 0.30 && g->w < sDigitH * 0.30) continue;
            if (g->h > sDigitH * 1.65) continue;
            if (g->h <= sDigitH * 0.50 && g->w <= sDigitH * 0.50 && g->w >= g->h * 0.55) {
                [stubBuf appendString:@"0"];
                continue;
            }
            char bestChar = '?';
            float bestScore = -1.0f;
            for (NSData *td in stubTemplates) {
                const DigitTemplate *tmpl = (const DigitTemplate *)td.bytes;
                float sim = CosineSim(g->vec, tmpl->vec);
                if (sim > bestScore) {
                    bestScore = sim;
                    bestChar = tmpl->label;
                }
            }
            if (bestChar != '?' && bestScore > 0.32f) {
                [stubBuf appendFormat:@"%c", bestChar];
            }
        }
        stubSeriesSerial = stubBuf;
    }

    // Build template bank: multi-font Persian templates + self-calibrated glyphs from Vision-localized serial/sayad boxes!
    NSMutableArray *templatesData = [NSMutableArray array];
    AddFontTemplates(templatesData);

    // Helper: convert normalized full-image box to ROI pixel rect
    CGRect (^BoxToRoiRect)(NSDictionary *) = ^CGRect(NSDictionary *b) {
        double bx = ([b[@"x"] doubleValue] - rx0) / (rx1 - rx0) * rw;
        double by = ([b[@"y"] doubleValue] - ry0) / (ry1 - ry0) * rh;
        double bw = [b[@"w"] doubleValue] / (rx1 - rx0) * rw;
        double bh = [b[@"h"] doubleValue] / (ry1 - ry0) * rh;
        return CGRectMake(bx, by, bw, bh);
    };

    // Locate serialBox, seriesBox, and sayadBox from roiLines (above sayad row = top half of QR)
    NSDictionary *serialLine = nil;
    NSDictionary *seriesLine = nil;
    NSDictionary *sayadLine = nil;
    double qrMidY = qy + qh * 0.45;
    double bestSerialX = -1.0;

    for (NSDictionary *ln in roiLines) {
        NSDictionary *b = ln[@"box"];
        double lx = [b[@"x"] doubleValue];
        double lw = [b[@"w"] doubleValue];
        double ly = [b[@"y"] doubleValue];
        double lh = [b[@"h"] doubleValue];
        double lcy = ly + lh * 0.5;
        NSString *txt = ln[@"text"] ?: @"";
        // Restrict upper line to the series+serial zone (not bleeding into bank emblem)
        if (lcy < qrMidY && txt.length >= 4 && (lx + lw) <= qx + qw * 4.25 && lw <= qw * 3.1) {
            if (lx > bestSerialX) {
                bestSerialX = lx;
                serialLine = ln;
            }
        } else if (lcy >= qrMidY && txt.length >= 10) {
            if (!sayadLine || [txt length] > [sayadLine[@"text"] length]) {
                sayadLine = ln;
            }
        }
    }

    if (serialLine) {
        double sx = [serialLine[@"box"][@"x"] doubleValue];
        double sy = [serialLine[@"box"][@"y"] doubleValue];
        double sh = [serialLine[@"box"][@"h"] doubleValue];
        double scy = sy + sh * 0.5;
        double bestSeriesDist = 1e9;
        for (NSDictionary *ln in roiLines) {
            if (ln == serialLine) continue;
            NSDictionary *b = ln[@"box"];
            double lx = [b[@"x"] doubleValue];
            double lw = [b[@"w"] doubleValue];
            double ly = [b[@"y"] doubleValue];
            double lh = [b[@"h"] doubleValue];
            double lcy = ly + lh * 0.5;
            if (fabs(lcy - scy) < qh * 0.45 && (lx + lw * 0.5) < sx) {
                double dist = sx - (lx + lw);
                if (dist < bestSeriesDist) {
                    bestSeriesDist = dist;
                    seriesLine = ln;
                }
            }
        }
    }

    // Collect candidate CCs in upper band, excluding edge noise (minX <= 3) and tall border lines
    GlyphCC rawUpper[128]; int nRaw = 0;
    double bandMinX = seriesLine ? fmax(4.0, BoxToRoiRect(seriesLine[@"box"]).origin.x - 6.0) : 4.0;
    double bandMaxX = serialLine ? (CGRectGetMaxX(BoxToRoiRect(serialLine[@"box"])) + 6.0) : (rw * 0.95);
    double qrTopInRoi = (qy - ry0) / (ry1 - ry0);
    double bandMinY = serialLine ? (BoxToRoiRect(serialLine[@"box"]).origin.y - 10.0) : 0.0;
    double bandMaxY = serialLine ? (CGRectGetMaxY(BoxToRoiRect(serialLine[@"box"])) + 10.0) : (qrTopInRoi + qrHInRoi * 0.50) * rh;
    if (seriesLine) {
        CGRect serR = BoxToRoiRect(seriesLine[@"box"]);
        bandMinY = fmin(bandMinY, serR.origin.y - 10.0);
        bandMaxY = fmax(bandMaxY, CGRectGetMaxY(serR) + 10.0);
    }

    for (int i = 0; i < numCC && nRaw < 128; i++) {
        if (ccs[i].minX >= bandMinX && ccs[i].cx <= bandMaxX &&
            ccs[i].cy >= bandMinY && ccs[i].cy <= bandMaxY) {
            rawUpper[nRaw++] = ccs[i];
        }
    }
    qsort(rawUpper, (size_t)nRaw, sizeof(GlyphCC), CmpCCByX);

    // Estimate digitH from median height of medium-tall components
    double heights[128]; int nH = 0;
    for (int i = 0; i < nRaw; i++) {
        if (rawUpper[i].h >= rh * 0.08 && rawUpper[i].h <= rh * 0.22 && rawUpper[i].w <= rawUpper[i].h * 1.3) {
            heights[nH++] = rawUpper[i].h;
        }
    }
    double estDigitH = qrHInRoi * 0.24 * rh;
    if (nH > 0) {
        for (int a = 0; a < nH; a++) {
            for (int b = a + 1; b < nH; b++) {
                if (heights[b] < heights[a]) { double t = heights[a]; heights[a] = heights[b]; heights[b] = t; }
            }
        }
        estDigitH = heights[nH / 2];
    }

    // Merge vertically split parts of the same glyph (e.g. broken ۵) across recent neighbors
    // and filter out vertical border bars (`h > 1.4 * estDigitH && w < 0.25 * h`)
    GlyphCC upperAllCCs[128]; int nUpperAll = 0;
    for (int i = 0; i < nRaw; i++) {
        GlyphCC g = rawUpper[i];
        if (g.h > estDigitH * 1.40 && g.w < g.h * 0.25) continue;
        if (g.h < estDigitH * 0.22 && g.w < estDigitH * 0.22) continue;
        BOOL merged = NO;
        for (int back = 1; back <= 3 && nUpperAll - back >= 0; back++) {
            GlyphCC *prev = &upperAllCCs[nUpperAll - back];
            int ov = (g.maxX < prev->maxX ? g.maxX : prev->maxX) - (g.minX > prev->minX ? g.minX : prev->minX);
            int minW = (g.w < prev->w) ? g.w : prev->w;
            if (minW > 0 && ov > minW * 0.45 && fabs(g.cy - prev->cy) < estDigitH * 0.90) {
                prev->minX = (g.minX < prev->minX) ? g.minX : prev->minX;
                prev->maxX = (g.maxX > prev->maxX) ? g.maxX : prev->maxX;
                prev->minY = (g.minY < prev->minY) ? g.minY : prev->minY;
                prev->maxY = (g.maxY > prev->maxY) ? g.maxY : prev->maxY;
                prev->w = prev->maxX - prev->minX + 1;
                prev->h = prev->maxY - prev->minY + 1;
                prev->area += g.area;
                prev->cx = (prev->minX + prev->maxX) / 2.0;
                prev->cy = (prev->minY + prev->maxY) / 2.0;
                NormalizeCCBitmap(bin, rw, rh, prev);
                merged = YES;
                break;
            }
        }
        if (!merged) {
            upperAllCCs[nUpperAll++] = g;
        }
    }
    free(bin);

    // Fit tilted linear baseline cy = slope * cx + intercept using tall digit-sized components
    double sumX = 0, sumY = 0, sumXX = 0, sumXY = 0; int nFit = 0;
    for (int i = 0; i < nUpperAll; i++) {
        if (upperAllCCs[i].h >= estDigitH * 0.65 && upperAllCCs[i].h <= estDigitH * 1.25 && upperAllCCs[i].w <= estDigitH * 1.1) {
            sumX += upperAllCCs[i].cx;
            sumY += upperAllCCs[i].cy;
            sumXX += upperAllCCs[i].cx * upperAllCCs[i].cx;
            sumXY += upperAllCCs[i].cx * upperAllCCs[i].cy;
            nFit++;
        }
    }
    double slope = 0.0, intercept = 0.0;
    if (nFit >= 3) {
        double denom = nFit * sumXX - sumX * sumX;
        if (fabs(denom) > 1e-6) {
            slope = (nFit * sumXY - sumX * sumY) / denom;
            intercept = (sumY - slope * sumX) / nFit;
        } else {
            intercept = sumY / nFit;
        }
    }

    // Remove off-baseline artifacts (e.g. rounded box bottom corners or label fragments)
    if (nFit >= 3) {
        int kept = 0;
        for (int i = 0; i < nUpperAll; i++) {
            double expectedY = slope * upperAllCCs[i].cx + intercept;
            if (fabs(upperAllCCs[i].cy - expectedY) <= estDigitH * 0.42) {
                upperAllCCs[kept++] = upperAllCCs[i];
            }
        }
        nUpperAll = kept;
    }

    // Pick rightmost `qrSerial.length` digit CCs (ignoring hyphens & specks) as serialCCs
    int serialIdxInUpper[32]; int nSerCC = 0;
    if (qrSerial.length >= 5) {
        for (int i = nUpperAll - 1; i >= 0 && nSerCC < (int)qrSerial.length; i--) {
            GlyphCC *g = &upperAllCCs[i];
            BOOL isHyphen = (g->w > g->h * 1.75 && g->h < estDigitH * 0.40);
            BOOL isSpeck = (g->h < estDigitH * 0.24 && g->w < estDigitH * 0.24);
            if (!isHyphen && !isSpeck) {
                serialIdxInUpper[nSerCC++] = i;
            }
        }
    }

    double digitH = estDigitH;
    int firstSerialPos = nUpperAll;
    if (nSerCC == (int)qrSerial.length) {
        firstSerialPos = serialIdxInUpper[nSerCC - 1];
        double sumSH = 0;
        int fontAgree = 0;
        for (int k = 0; k < nSerCC; k++) {
            int idx = serialIdxInUpper[nSerCC - 1 - k];
            sumSH += upperAllCCs[idx].h;
            char expected = (char)[qrSerial characterAtIndex:(NSUInteger)k];
            char bestChar = '?'; float bestScore = -1.0f;
            for (NSData *td in templatesData) {
                const DigitTemplate *tmpl = (const DigitTemplate *)td.bytes;
                float sim = CosineSim(upperAllCCs[idx].vec, tmpl->vec);
                if (sim > bestScore) { bestScore = sim; bestChar = tmpl->label; }
            }
            if (bestChar == expected) fontAgree++;
        }
        digitH = sumSH / nSerCC;
        // Only self-calibrate if serial CCs align reasonably with font templates (prevents shifted calibration)
        if (fontAgree >= nSerCC / 2) {
            for (int k = 0; k < nSerCC; k++) {
                int idx = serialIdxInUpper[nSerCC - 1 - k];
                DigitTemplate tmpl;
                tmpl.label = (char)[qrSerial characterAtIndex:(NSUInteger)k];
                memcpy(tmpl.vec, upperAllCCs[idx].vec, sizeof(tmpl.vec));
                [templatesData addObject:[NSData dataWithBytes:&tmpl length:sizeof(tmpl)]];
                [templatesData addObject:[NSData dataWithBytes:&tmpl length:sizeof(tmpl)]];
                [templatesData addObject:[NSData dataWithBytes:&tmpl length:sizeof(tmpl)]];
            }
        }
    }

    // Calibrate from sayadLine CCs if exact 16 digits
    if (sayadLine && qrSayad.length == 16) {
        CGRect syr = BoxToRoiRect(sayadLine[@"box"]);
        GlyphCC sayadCCs[64]; int nSayCC = 0;
        for (int i = 0; i < numCC && nSayCC < 64; i++) {
            if (ccs[i].cx >= syr.origin.x - 4 && ccs[i].cx <= syr.origin.x + syr.size.width + 4 &&
                ccs[i].cy >= syr.origin.y - 6 && ccs[i].cy <= syr.origin.y + syr.size.height + 6) {
                if (ccs[i].h >= digitH * 0.24 || ccs[i].w >= digitH * 0.24) {
                    sayadCCs[nSayCC++] = ccs[i];
                }
            }
        }
        qsort(sayadCCs, (size_t)nSayCC, sizeof(GlyphCC), CmpCCByX);
        if (nSayCC == 16) {
            for (int i = 0; i < 16; i++) {
                DigitTemplate tmpl;
                tmpl.label = (char)[qrSayad characterAtIndex:(NSUInteger)i];
                memcpy(tmpl.vec, sayadCCs[i].vec, sizeof(tmpl.vec));
                [templatesData addObject:[NSData dataWithBytes:&tmpl length:sizeof(tmpl)]];
                [templatesData addObject:[NSData dataWithBytes:&tmpl length:sizeof(tmpl)]];
            }
        }
    }

    // Decode all components to the LEFT of `firstSerialPos` as `series`!
    NSString *recognizedSeries = @"";
    if (nSerCC == (int)qrSerial.length && firstSerialPos > 0) {
        int serialStartX = upperAllCCs[firstSerialPos].minX;
        NSMutableString *seriesBuf = [NSMutableString string];
        int lastSeriesMaxX = -1;
        for (int i = 0; i < firstSerialPos; i++) {
            GlyphCC *g = &upperAllCCs[i];
            if (g->maxX >= serialStartX - 2) continue; // touches/overlaps first serial digit or its frame
            if (lastSeriesMaxX >= 0) {
                double gapPrev = (double)(g->minX - lastSeriesMaxX);
                double gapSerial = (double)(serialStartX - g->maxX);
                // Ignore isolated border/corner strokes clinging right next to the serial box
                if (gapPrev > digitH * 0.72 && gapSerial < digitH * 0.35) {
                    continue;
                }
            }
            BOOL isHyphen = (g->w > g->h * 1.75 && g->h < digitH * 0.40);
            if (isHyphen) {
                [seriesBuf appendString:@"-"];
                lastSeriesMaxX = g->maxX;
                continue;
            }
            BOOL isSpeck = (g->h < digitH * 0.24 && g->w < digitH * 0.24);
            if (isSpeck) continue;

            // Only treat genuinely half-height compact diamond dot as Persian '0' (۰)
            if (g->h <= digitH * 0.48 && g->w <= digitH * 0.48 && g->w >= g->h * 0.55) {
                [seriesBuf appendString:@"0"];
                lastSeriesMaxX = g->maxX;
                continue;
            }

            char bestChar = '?';
            float bestScore = -1.0f;
            for (NSData *td in templatesData) {
                const DigitTemplate *tmpl = (const DigitTemplate *)td.bytes;
                float sim = CosineSim(g->vec, tmpl->vec);
                if (sim > bestScore) {
                    bestScore = sim;
                    bestChar = tmpl->label;
                }
            }
            if (bestChar != '?' && bestScore > 0.30f) {
                [seriesBuf appendFormat:@"%c", bestChar];
                lastSeriesMaxX = g->maxX;
            }
        }
        recognizedSeries = seriesBuf;
    }
    free(ccs);

    return @{
        @"roi_lines": roiLines,
        @"roi_series": recognizedSeries ?: @"",
        @"stub_series_serial": stubSeriesSerial ?: @"",
        @"qr_serial": qrSerial ?: @"",
        @"qr_sayad": qrSayad ?: @""
    };
}

static NSDictionary *ProcessImageFile(NSString *imagePath) {
    NSURL *url = [NSURL fileURLWithPath:imagePath];
    if (![[NSFileManager defaultManager] fileExistsAtPath:imagePath]) {
        return @{@"ok": @NO, @"error": [NSString stringWithFormat:@"File not found: %@", imagePath]};
    }

    CGImageRef orig = CreateUprightCGImage(url, 2200);
    if (!orig) {
        return @{@"ok": @NO, @"error": @"Unable to decode image"};
    }

    NSMutableArray *lines = [NSMutableArray array];
    NSArray *barcodes = DetectBarcodesRobustly(orig);
    NSString *roiSeries = @"";
    NSString *stubSeriesSerial = @"";
    NSString *qrSerial = @"";
    NSString *qrSayad = @"";
    id headerBoxObj = [NSNull null];

    if (barcodes.count > 0) {
        NSDictionary *bc = barcodes[0];
        NSDictionary *qb = bc[@"box"];
        NSString *sym = bc[@"symbology"] ?: @"";
        BOOL isStubBarcode = [sym containsString:@"DataMatrix"];
        double qx = [qb[@"x"] doubleValue];
        double qy = [qb[@"y"] doubleValue];
        double qw = [qb[@"w"] doubleValue];
        double qh = [qb[@"h"] doubleValue];
        double hx0 = fmax(0.0, qx - qw * 0.08);
        double hy0 = fmax(0.0, qy - qh * (isStubBarcode ? 0.35 : 0.55));
        double hx1 = fmin(1.0, qx + qw * (isStubBarcode ? 5.80 : 4.35));
        double hy1 = fmin(1.0, qy + qh * (isStubBarcode ? 2.25 : 2.05));
        headerBoxObj = @{
            @"x": @(hx0),
            @"y": @(hy0),
            @"w": @(hx1 - hx0),
            @"h": @(hy1 - hy0)
        };

        NSDictionary *roiInfo = AnalyzeSayadROI(orig, qb, bc[@"payload"], sym);
        if ([roiInfo[@"roi_lines"] isKindOfClass:[NSArray class]]) {
            [lines addObjectsFromArray:roiInfo[@"roi_lines"]];
        }
        roiSeries = roiInfo[@"roi_series"] ?: @"";
        stubSeriesSerial = roiInfo[@"stub_series_serial"] ?: @"";
        qrSerial = roiInfo[@"qr_serial"] ?: @"";
        qrSayad = roiInfo[@"qr_sayad"] ?: @"";
    }

    if (qrSayad.length != 16 || qrSerial.length < 5) {
        size_t iw = CGImageGetWidth(orig);
        size_t ih = CGImageGetHeight(orig);

        if (barcodes.count > 0 && ![headerBoxObj isEqual:[NSNull null]]) {
            NSDictionary *hb = (NSDictionary *)headerBoxObj;
            CGRect hRect = CGRectMake(
                [hb[@"x"] doubleValue] * iw,
                [hb[@"y"] doubleValue] * ih,
                [hb[@"w"] doubleValue] * iw,
                [hb[@"h"] doubleValue] * ih
            );
            CGImageRef hCrop = CGImageCreateWithImageInRect(orig, hRect);
            if (hCrop) {
                CGImageRef hUp = CreateUpscaledCGImageIfSmall(hCrop);
                CGImageRelease(hCrop);
                if (hUp) {
                    VNImageRequestHandler *hhnd = [[VNImageRequestHandler alloc] initWithCGImage:hUp options:@{}];
                    VNRecognizeTextRequest *htr = [[VNRecognizeTextRequest alloc] init];
                    htr.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
                    htr.recognitionLanguages = @[@"ar-SA", @"en-US"];
                    htr.usesLanguageCorrection = NO;
                    if ([hhnd performRequests:@[htr] error:nil]) {
                        double hx0 = [hb[@"x"] doubleValue];
                        double hy0 = [hb[@"y"] doubleValue];
                        double hw = [hb[@"w"] doubleValue];
                        double hh = [hb[@"h"] doubleValue];
                        for (VNRecognizedTextObservation *obs in htr.results) {
                            VNRecognizedText *cand = [[obs topCandidates:1] firstObject];
                            if (!cand) continue;
                            CGRect bb = obs.boundingBox;
                            double topY = 1.0 - (bb.origin.y + bb.size.height);
                            [lines addObject:@{
                                @"text": cand.string ?: @"",
                                @"confidence": @(cand.confidence),
                                @"box": @{
                                    @"x": @(hx0 + bb.origin.x * hw),
                                    @"y": @(hy0 + topY * hh),
                                    @"w": @(bb.size.width * hw),
                                    @"h": @(bb.size.height * hh)
                                }
                            }];
                        }
                    }
                    CGImageRelease(hUp);
                }
            }
        } else {
            VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:orig options:@{}];
            VNRecognizeTextRequest *textRequest = [[VNRecognizeTextRequest alloc] init];
            textRequest.recognitionLevel = VNRequestTextRecognitionLevelFast;
            textRequest.recognitionLanguages = @[@"ar-SA", @"en-US"];
            textRequest.usesLanguageCorrection = NO;
            textRequest.minimumTextHeight = 0.02f;
            if ([handler performRequests:@[textRequest] error:nil]) {
                for (VNRecognizedTextObservation *obs in textRequest.results) {
                    VNRecognizedText *cand = [[obs topCandidates:1] firstObject];
                    if (!cand) continue;
                    CGRect bb = obs.boundingBox;
                    double topY = 1.0 - (bb.origin.y + bb.size.height);
                    [lines addObject:@{
                        @"text": cand.string ?: @"",
                        @"confidence": @(cand.confidence),
                        @"box": @{
                            @"x": @(bb.origin.x),
                            @"y": @(topY),
                            @"w": @(bb.size.width),
                            @"h": @(bb.size.height)
                        }
                    }];
                }
            }

            CGRect ulRect = CGRectMake(0, 0, iw * 0.60, ih * 0.48);
            CGImageRef ulCrop = CGImageCreateWithImageInRect(orig, ulRect);
            if (ulCrop) {
                size_t uw = CGImageGetWidth(ulCrop);
                size_t uh = CGImageGetHeight(ulCrop);
                size_t scale = (uw < 1200) ? 2 : 1;
                uint8_t *uGray = CreateRedChannelGrayBuffer(ulCrop, uw * scale, uh * scale);
                CGImageRelease(ulCrop);
                if (uGray) {
                    CGImageRef uEnh = CreateCGImageFromGray(uGray, uw * scale, uh * scale, 2.3);
                    free(uGray);
                    if (uEnh) {
                        VNImageRequestHandler *uhnd = [[VNImageRequestHandler alloc] initWithCGImage:uEnh options:@{}];
                        VNRecognizeTextRequest *utr = [[VNRecognizeTextRequest alloc] init];
                        utr.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
                        utr.recognitionLanguages = @[@"ar-SA", @"en-US"];
                        utr.usesLanguageCorrection = NO;
                        utr.minimumTextHeight = 0.02f;
                        if ([uhnd performRequests:@[utr] error:nil]) {
                            for (VNRecognizedTextObservation *obs in utr.results) {
                                VNRecognizedText *cand = [[obs topCandidates:1] firstObject];
                                if (!cand) continue;
                                CGRect bb = obs.boundingBox;
                                double topY = 1.0 - (bb.origin.y + bb.size.height);
                                [lines addObject:@{
                                    @"text": cand.string ?: @"",
                                    @"confidence": @(cand.confidence),
                                    @"box": @{
                                        @"x": @(bb.origin.x * 0.60),
                                        @"y": @(topY * 0.48),
                                        @"w": @(bb.size.width * 0.60),
                                        @"h": @(bb.size.height * 0.48)
                                    }
                                }];
                            }
                        }
                        CGImageRelease(uEnh);
                    }
                }
            }
        }
    }

    CGImageRelease(orig);
    return @{
        @"ok": @YES,
        @"lines": lines,
        @"barcodes": barcodes,
        @"roi_series": roiSeries,
        @"stub_series_serial": stubSeriesSerial,
        @"qr_serial": qrSerial,
        @"qr_sayad": qrSayad,
        @"header_box": headerBoxObj
    };
}

static void WarmupTextVision(void) {
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceGray();
    CGContextRef ctx = CGBitmapContextCreate(NULL, 64, 64, 8, 64, cs, kCGBitmapByteOrderDefault);
    CGColorSpaceRelease(cs);
    if (!ctx) return;
    CGContextSetGrayFillColor(ctx, 1.0, 1.0);
    CGContextFillRect(ctx, CGRectMake(0, 0, 64, 64));
    CGImageRef dummy = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    if (dummy) {
        VNImageRequestHandler *h = [[VNImageRequestHandler alloc] initWithCGImage:dummy options:@{}];
        VNRecognizeTextRequest *r = [[VNRecognizeTextRequest alloc] init];
        r.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
        r.recognitionLanguages = @[@"ar-SA", @"en-US"];
        [h performRequests:@[r] error:nil];
        CGImageRelease(dummy);
    }
}

int main(int argc, const char * argv[]) {
    @autoreleasepool {
        if (argc >= 4 && strcmp(argv[1], "--preprocess") == 0) {
            NSString *inPath = [NSString stringWithUTF8String:argv[2]];
            NSString *outPath = [NSString stringWithUTF8String:argv[3]];
            int rc = PreprocessImageToJPEG(inPath, outPath, 1.15);
            if (rc != 0) {
                fprintf(stderr, "Preprocess failed (%d)\n", rc);
                return rc;
            }
            printf("{\"ok\":true,\"orientation_fixed\":true,\"contrast\":1.15}\n");
            return 0;
        }
        if (argc >= 2 && strcmp(argv[1], "--worker") == 0) {
            printf("{\"ready\":true}\n");
            fflush(stdout);
            dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
                @autoreleasepool {
                    WarmupTextVision();
                }
            });
            char lineBuf[4096];
            while (fgets(lineBuf, sizeof(lineBuf), stdin) != NULL) {
                @autoreleasepool {
                    size_t len = strlen(lineBuf);
                    while (len > 0 && (lineBuf[len - 1] == '\n' || lineBuf[len - 1] == '\r')) {
                        lineBuf[--len] = '\0';
                    }
                    if (len == 0) continue;
                    NSString *p = [NSString stringWithUTF8String:lineBuf];
                    NSDictionary *res = ProcessImageFile(p);
                    NSData *jsonData = [NSJSONSerialization dataWithJSONObject:res options:0 error:nil];
                    if (jsonData) {
                        fwrite(jsonData.bytes, 1, jsonData.length, stdout);
                    } else {
                        printf("{\"ok\":false,\"error\":\"JSON serialization failed\"}");
                    }
                    printf("\n");
                    fflush(stdout);
                }
            }
            return 0;
        }
        if (argc < 2) {
            fprintf(stderr, "Usage: ocr_helper <image_path> | ocr_helper --worker | ocr_helper --preprocess <in_path> <out_jpg>\n");
            return 1;
        }

        NSString *imagePath = [NSString stringWithUTF8String:argv[1]];
        NSDictionary *outObj = ProcessImageFile(imagePath);
        NSData *jsonData = [NSJSONSerialization dataWithJSONObject:outObj options:0 error:nil];
        fwrite(jsonData.bytes, 1, jsonData.length, stdout);
        printf("\n");
        return [outObj[@"ok"] boolValue] ? 0 : 2;
    }
}
