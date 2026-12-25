// SPDX-License-Identifier: GPL-3.0-or-later
#include "gamepad.h"
#include <string.h>
#include "device/usbd_pvt.h"
#include "freertos/FreeRTOS.h"
#include "tinyusb.h"
#include "tinyusb_default_config.h"

#define EP_IN 0x81
#define EP_OUT 0x02

static const tusb_desc_device_t DEVICE = {
    .bLength = sizeof(tusb_desc_device_t), .bDescriptorType = TUSB_DESC_DEVICE, .bcdUSB = 0x0200,
    .bDeviceClass = 0xff, .bDeviceSubClass = 0xff, .bDeviceProtocol = 0xff, .bMaxPacketSize0 = 64,
    .idVendor = 0x045e, .idProduct = 0x028e, .bcdDevice = 0x0114,
    .iManufacturer = 1, .iProduct = 2, .iSerialNumber = 3, .bNumConfigurations = 1,
};
static const uint8_t CONFIG[] = {
    9, 2, 48, 0, 1, 1, 0, 0x80, 250,
    9, 4, 0, 0, 2, 0xff, 0x5d, 0x01, 0,
    16, 0x21, 0x10, 0x01, 0x01, 0x24, EP_IN, 0x14, 0x03, 0x00, 0x03, 0x13, EP_OUT, 0x00, 0x03, 0x00,
    7, 5, EP_IN, 3, 32, 0, 4,
    7, 5, EP_OUT, 3, 32, 0, 8,
};
static const char *STRINGS[] = { "\x09\x04", "DIY", "Xbox One pad adapter (ESP32)", "1" };

static uint8_t report[20] = { 0x00, 0x14 }, in_buf[32], out_buf[32], ctl[256];
static bool dirty, running;
static portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;

static void send(void)
{
    if (!running || !tud_ready() || !usbd_edpt_claim(0, EP_IN))
        return;                                 // the finished transfer calls again
    portENTER_CRITICAL(&lock);
    bool go = dirty;
    dirty = false;
    memcpy(in_buf, report, sizeof(report));
    portEXIT_CRITICAL(&lock);
    if (!go || !usbd_edpt_xfer(0, EP_IN, in_buf, sizeof(report), false))
        usbd_edpt_release(0, EP_IN);
}

void gamepad_input(const uint8_t *g)
{
    uint16_t b = g[0] | g[1] << 8, lt = g[2] | g[3] << 8, rt = g[4] | g[5] << 8;
    // GIP: 2 menu 3 view 4 A 5 B 6 X 7 Y 8 up 9 down 10 left 11 right 12 LB 13 RB 14 LS 15 RS
    uint8_t lo = (b >> 8 & 0x0f) | (b >> 2 & 1) << 4 | (b >> 3 & 1) << 5 | (b >> 14 & 3) << 6;
    uint8_t hi = (b >> 12 & 3) | (b & 0xf0);
    portENTER_CRITICAL(&lock);
    report[2] = lo;
    report[3] = hi | (report[3] & 4);
    report[4] = lt >> 2; report[5] = rt >> 2;
    memcpy(report + 6, g + 6, 8);               // the sticks have the same format
    dirty = true;
    portEXIT_CRITICAL(&lock);
    send();
}

void gamepad_guide(bool down)
{
    portENTER_CRITICAL(&lock);
    report[3] = (report[3] & ~4) | (down ? 4 : 0);
    dirty = true;
    portEXIT_CRITICAL(&lock);
    send();
}

void gamepad_release(void)
{
    portENTER_CRITICAL(&lock);
    memset(report + 2, 0, sizeof(report) - 2);
    dirty = true;
    portEXIT_CRITICAL(&lock);
    send();
}

// ---- TinyUSB class driver for the controller's vendor-specific interface ---------------------

static void drv_init(void) {}
static bool drv_deinit(void) { return true; }
static void drv_reset(uint8_t rhport) { on_vibration(0, 0); }

static uint16_t drv_open(uint8_t rhport, const tusb_desc_interface_t *itf, uint16_t max_len)
{
    if (itf->bInterfaceClass != 0xff || itf->bInterfaceSubClass != 0x5d || itf->bInterfaceProtocol != 1)
        return 0;
    const uint8_t *d = (const uint8_t *)itf;
    uint16_t used = 0;
    int eps = 0;
    while (used < max_len && eps < itf->bNumEndpoints) {
        if (tu_desc_type(d) == TUSB_DESC_ENDPOINT) {
            if (!usbd_edpt_open(rhport, (const tusb_desc_endpoint_t *)d))
                return 0;
            eps++;
        }
        used += tu_desc_len(d);
        d = tu_desc_next(d);
    }
    usbd_edpt_xfer(rhport, EP_OUT, out_buf, sizeof(out_buf), false);
    return used;
}

static bool drv_control(uint8_t rhport, uint8_t stage, const tusb_control_request_t *r) { return false; }

static bool drv_xfer(uint8_t rhport, uint8_t ep, xfer_result_t result, uint32_t n)
{
    if (ep == EP_OUT) {
        if (result == XFER_RESULT_SUCCESS && n >= 5 && out_buf[0] == 0 && out_buf[1] == 8)
            on_vibration((out_buf[3] * 100 + 254) / 255, (out_buf[4] * 100 + 254) / 255);
        usbd_edpt_xfer(rhport, EP_OUT, out_buf, sizeof(out_buf), false);
    } else {
        send();
    }
    return true;
}

const usbd_class_driver_t *usbd_app_driver_get_cb(uint8_t *count)
{
    static const usbd_class_driver_t D = {
        .name = "xpad", .init = drv_init, .deinit = drv_deinit, .reset = drv_reset, .open = drv_open,
        .control_xfer_cb = drv_control, .xfer_cb = drv_xfer,
    };
    *count = 1;
    return &D;
}

bool tud_vendor_control_xfer_cb(uint8_t rhport, uint8_t stage, const tusb_control_request_t *r)
{
    if (stage != CONTROL_STAGE_SETUP)
        return true;
    if (r->bmRequestType == 0xc1 && r->bRequest == 1) {         // xpad asks this once at the start
        memset(ctl, 0, 20);
        return tud_control_xfer(rhport, r, ctl, 20);
    }
    if (r->bmRequestType == 0xc0 && r->bRequest == 0x43)        // our own: statistics as text
        return tud_control_xfer(rhport, r, ctl, on_statistics((char *)ctl, sizeof(ctl)));
    if (r->bmRequestType == 0x40 && r->bRequest == 0x44) {      // our own: switch the pad off
        on_switch_off();
        return tud_control_status(rhport, r);
    }
    return false;
}

static void event(tinyusb_event_t *e, void *arg)
{
    if (e->id == TINYUSB_EVENT_DETACHED)
        on_vibration(0, 0);
    else if (e->id == TINYUSB_EVENT_ATTACHED) {
        dirty = true;                           // tell the computer the current state
        send();
    }
}

void gamepad_start(void)
{
    tinyusb_config_t c = TINYUSB_DEFAULT_CONFIG(event);
    c.descriptor.device = &DEVICE;
    c.descriptor.full_speed_config = CONFIG;
    c.descriptor.string = STRINGS;
    c.descriptor.string_count = 4;
    running = tinyusb_driver_install(&c) == ESP_OK;
}

void gamepad_stop(void)
{
    running = false;
    tinyusb_driver_uninstall();
}
