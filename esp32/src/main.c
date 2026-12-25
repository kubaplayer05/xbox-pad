// SPDX-License-Identifier: GPL-3.0-or-later
// Xbox One pad adapter: talks to the pad like the Xbox wireless dongle and passes its
// input to the computer over USB. What the pad expects was measured with ../laptop.
//
// Without a pad the board is a serial device, so it can always be reprogrammed. When the pad
// connects it becomes a USB gamepad (gamepad.c), until the pad has been gone for 10 s.
// If espad.py talks to it first, it stays a serial device and uses these lines instead:
// A short press on BOOT starts pairing.
//
// To the computer:   I<28 hex>  input report    G0/G1  Xbox button    S<text>  state    #<text>  notes
// From the computer: V<l>,<r>   vibration 0-100 (repeat every second)  P  pair  K<mac>  only this pad
//                    T<mac>     send test frames ?  statistics
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/usb_serial_jtag.h"
#include "esp_system.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "gamepad.h"
#include "addresses.h"                       // see addresses.example.h

#define CHANNEL 1
#define BEACON_US 102400
#define MAX_FRAME 160
#define MIN_PAIR_RSSI -62

typedef struct { int64_t t; int8_t rssi; uint8_t len; uint8_t d[MAX_FRAME]; } frame_t;
typedef struct { uint8_t len; uint8_t d[64]; } out_t;

static uint8_t mac[6] = HOST_ADDRESS;
static uint8_t pad[6] = PAD_ADDRESS;
static QueueHandle_t rx_queue;
static volatile bool pairing, cmd_pair, cmd_stats, cmd_test;
static volatile bool serial_mode, usb_mode, want_usb, hold;     // hold: vibration stays until changed
static volatile int64_t idle_limit = 15 * 60 * 1000000LL;     // then switch the pad off, to save its batteries
static volatile bool cmd_off;
static int64_t gone_at, active_at;
static uint8_t still[14] __attribute__((aligned(2)));
static uint8_t test_mac[6];
static volatile int want_l, want_r;
static volatile int64_t want_at;
static uint32_t n_rx, n_drop, n_tx, n_txerr, n_in, n_lost, n_hole20, n_hole50, max_reply_us, n_conn;

// The library only lets a program send a few types of frames. The pad needs three more.
int ieee80211_raw_frame_sanity_check(int32_t ifx, int32_t buf, int32_t len) { return 0; }

static void say(const char *fmt, ...)
{
    if (usb_mode)
        return;
    char b[280];
    va_list a;
    va_start(a, fmt);
    int n = vsnprintf(b, sizeof(b) - 1, fmt, a);
    va_end(a);
    if (n > (int)sizeof(b) - 2)
        n = sizeof(b) - 2;
    b[n++] = '\n';
    usb_serial_jtag_write_bytes(b, n, 0);       // never wait for the computer
}

static esp_err_t tx(const uint8_t *f, int len)
{
    esp_err_t e = esp_wifi_80211_tx(WIFI_IF_STA, f, len, true);
    n_tx++;
    if (e != ESP_OK)
        n_txerr++;
    return e;
}

static int header(uint8_t *f, uint16_t fc, const uint8_t *to)
{
    memset(f, 0, 24);
    f[0] = fc; f[1] = fc >> 8;
    memcpy(f + 4, to, 6);
    memcpy(f + 10, mac, 6);
    memcpy(f + 16, mac, 6);
    return 24;
}

static esp_err_t tx_mgmt(uint8_t subtype, const uint8_t *to, const uint8_t *body, int n)
{
    uint8_t f[64];
    int len = header(f, subtype << 4, to);
    memcpy(f + len, body, n);
    return tx(f, len + n);
}

static const uint8_t PAIR_REPLY[] = { 0x70, 0x02, 0x00, 0x45, 0x55, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };
static const uint8_t ASSOC_REPLY[14] = { 0, 0, 0x10, 0x01, 0, 0x0f };

static void beacon(void *arg)
{
    static const uint8_t all[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };
    uint8_t f[56];
    int n = header(f, 0x0080, all);
    int64_t t = esp_timer_get_time();
    memcpy(f + n, &t, 8); n += 8;
    const uint8_t rest[] = { 100, 0, 0x31, 0xc6, 0, 0,
        0xdd, 0x10, 0x00, 0x50, 0xf2, 0x11, 0x01, 0x10, pairing, 0xa5, 0x30, 0x99, CHANNEL, 0, 0, 0, 0, 0 };
    memcpy(f + n, rest, sizeof(rest)); n += sizeof(rest);
    tx(f, n);
}

// ---- the pad's own protocol (GIP) ------------------------------------------------------------

static out_t outq[8];
static int n_out;
static uint8_t gseq;
static bool connected, got_input;
static int64_t last_rx, in_at, change_at, power_at, sent_at, motor_at, motor_due = INT64_MAX, pair_until, paired_at;
static int asked, motor_left, cur_l, cur_r;
static uint8_t last_input[14], last_gseq;
static uint16_t last_seq;
static uint32_t chunk_total;

static void gip(uint8_t cmd, uint8_t opts, int seq, const void *data, uint8_t n)
{
    if (n_out >= 8 || n > 30)
        return;
    out_t *o = &outq[n_out++];
    int len = header(o->d, 0x0288, pad);
    o->d[len++] = 0; o->d[len++] = 0;           // QoS control
    if (seq < 0) {
        gseq = gseq % 255 + 1;
        seq = gseq;
    }
    o->d[len++] = cmd; o->d[len++] = opts; o->d[len++] = seq; o->d[len++] = n;
    memcpy(o->d + len, data, n);
    o->len = len + n;
}

static void power_on(int64_t now) { gip(0x05, 0x20, -1, "\0", 1); power_at = now; }
static void led(void) { gip(0x0a, 0x20, -1, "\0\x01\x14", 3); }

static void flush(int64_t now)
{
    for (int i = 0; i < n_out; i++)
        tx(outq[i].d, outq[i].len);
    if (n_out)
        sent_at = now;
    n_out = 0;
}

// Did somebody touch the pad? Resting sticks wander a little, so small movements don't count.
static bool touched(const uint8_t *p)
{
    const int16_t *a = (const int16_t *)p, *b = (const int16_t *)still;
    bool t = a[0] != b[0];
    for (int i = 1; i < 7; i++)
        t |= abs(a[i] - b[i]) > (i < 3 ? 100 : 3000);
    return t;
}

static void on_gip(const uint8_t *d, int len, int64_t now)
{
    while (len >= 4) {
        uint8_t cmd = d[0], opts = d[1], seq = d[2];
        int off = 3;
        uint32_t v[2] = { 0, 0 };
        for (int i = 0; i < ((opts & 0x80) ? 2 : 1); i++)
            for (int sh = 0; off < len && sh < 28; sh += 7) {
                uint8_t b = d[off++];
                v[i] |= (uint32_t)(b & 0x7f) << sh;
                if (!(b & 0x80))
                    break;
            }
        int n = v[0];
        const uint8_t *p = d + off;
        if (!cmd || n < 0 || off + n > len)
            return;
        if (opts & 0x10) {                      // it wants an acknowledgement
            uint32_t pos = n, left = 0;
            if (opts & 0x80) {
                if (opts & 0x40)
                    chunk_total = v[1];
                else
                    pos += v[1];
                left = chunk_total > pos ? chunk_total - pos : 0;
            }
            uint8_t a[9] = { 0, cmd, 0x20 | (opts & 0x0f), pos, pos >> 8, 0, 0, left, left >> 8 };
            gip(0x01, 0x20 | (opts & 0x0f), seq, a, 9);
        }
        if (cmd == 0x04 && (opts & 0x80) && n == 0) {
            say("#pad identified itself");      // identifying cancels an earlier power-on
            power_on(now); led();
        } else if (cmd == 0x20 && n >= 14) {
            if (got_input) {
                int gap = (seq - last_gseq + 255) % 255;
                n_lost += gap > 1 ? gap - 1 : 0;
            } else {
                say("Sinput");
            }
            got_input = true; last_gseq = seq; in_at = now; n_in++;
            uint8_t al[14] __attribute__((aligned(2)));
            memcpy(al, p, 14);
            if (touched(al)) {
                memcpy(still, al, 14);
                active_at = now;
            }
            want_usb = !serial_mode;            // app_main makes the switch
            if (memcmp(last_input, p, 14)) {
                if (usb_mode) {
                    gamepad_input(p);
                } else {
                    char h[32] = "I";
                    for (int i = 0; i < 14; i++)
                        sprintf(h + 1 + 2 * i, "%02x", p[i]);
                    say("%s", h);
                }
                memcpy(last_input, p, 14);
                change_at = now; asked = 0;
            }
        } else if (cmd == 0x07 && n >= 1) {
            active_at = now;
            if (usb_mode)
                gamepad_guide(p[0] & 1);
            else
                say("G%d", p[0] & 1);
        }
        d += off + n; len -= off + n;
    }
}

static void remember_pad(bool save)
{
    nvs_handle_t h;
    uint8_t m[6];
    size_t n = 6;
    if (nvs_open("adapter", NVS_READWRITE, &h) != ESP_OK)
        return;
    bool have = nvs_get_blob(h, "pad", m, &n) == ESP_OK && n == 6;
    if (!save && have)
        memcpy(pad, m, 6);
    else if (save && !(have && !memcmp(m, pad, 6)) && nvs_set_blob(h, "pad", pad, 6) == ESP_OK)
        nvs_commit(h);
    nvs_close(h);
}

static void hello(int64_t now)
{
    connected = true; got_input = false; n_out = 0; n_conn++;
    memset(last_input, 0, sizeof(last_input));
    last_rx = in_at = active_at = now; asked = 2; last_seq = 0xffff;
    gip(0x04, 0x20, -1, "", 0);
    power_on(now);
    say("Sconnected");
}

static void gone(const char *why)
{
    if (connected)
        say("Sgone %s", why);
    connected = got_input = false; n_out = 0;
    gone_at = esp_timer_get_time();
    if (usb_mode)
        gamepad_release();
}

static bool ask_due(int64_t now)                // the pad reports only changes; make it repeat its state
{
    if (asked < 2)
        return now - change_at > (asked ? 400000 : 150000) && now - power_at > 100000;
    return now - in_at > 1000000 && now - power_at > 1000000;
}

static void rumble(int64_t now)
{
    int l = want_l, r = want_r;
    if (!hold && now - want_at > 1500000)                // the computer stopped asking
        l = r = 0;
    if (l != cur_l || r != cur_r) {
        cur_l = l; cur_r = r; motor_due = now; motor_left = 3;
    }
    if (now < motor_due || now - motor_at < 10000)
        return;
    uint8_t d[9] = { 0, 0x0f, 0, 0, l, r, 0xff, 0, 0 };     // at most 2.55 s, renewed every second
    gip(0x09, 0x00, -1, d, 9);
    motor_at = now;
    if (l || r)
        motor_due = now + 1000000;
    else
        motor_due = --motor_left > 0 ? now + 100000 : INT64_MAX;
}

static void on_frame(const frame_t *f)
{
    const uint8_t *d = f->d;
    int64_t now = esp_timer_get_time();
    uint8_t fc = d[0];
    bool ours = !memcmp(d + 10, pad, 6);

    if (fc == 0x70 && f->len >= 26 && d[24] == 0x70 && d[25] == 0x01) {
        if (!pairing || f->rssi < MIN_PAIR_RSSI)
            return;
        tx_mgmt(7, d + 10, PAIR_REPLY, sizeof(PAIR_REPLY));
        memcpy(pad, d + 10, 6);
        pairing = false; paired_at = now;
        say("Spairing answered %02x%02x%02x%02x%02x%02x rssi %d", pad[0], pad[1], pad[2], pad[3], pad[4], pad[5], f->rssi);
    } else if (!ours) {
        return;
    } else if (fc == 0x00 || fc == 0x20) {
        tx_mgmt(fc ? 3 : 1, pad, ASSOC_REPLY, sizeof(ASSOC_REPLY));
        if (!connected || now - last_rx > 50000)
            hello(now);
        if (pair_until)
            remember_pad(true);                 // it came back after pairing
        pairing = false; pair_until = 0;
    } else if (fc == 0xa0 || fc == 0xc0) {
        gone("pad left");
    } else if ((fc & 0x0c) == 0x08) {
        if (!connected)
            hello(now);
        else if (now - last_rx > 20000)
            n_hole20++, n_hole50 += now - last_rx > 50000;
        last_rx = now;
        uint16_t seq = d[22] | d[23] << 8;
        if ((fc & 0xf0) == 0x80 && !((d[1] & 0x08) && seq == last_seq)) {
            last_seq = seq;
            on_gip(d + 26, f->len - 26, now);
        }
        rumble(now);
        if (cmd_off || now - active_at > idle_limit) {
            gip(0x05, 0x20, -1, "\x04", 1);       // switch off
            cmd_off = false; active_at = now;
        } else if (ask_due(now)) {
            power_on(now); asked++;
        } else if (!n_out && now - sent_at > 100000) {
            led();                              // it gives up without a regular packet
        }
        flush(now);
    } else {
        return;
    }
    uint32_t took = esp_timer_get_time() - f->t;
    if (took > max_reply_us)
        max_reply_us = took;
}

static void frame_test(void)
{
    static const struct { uint8_t fc0, fc1; const char *name; } K[] = {
        { 0x70, 0, "pairing reply" }, { 0x10, 0, "connect reply" }, { 0x88, 2, "data" }, { 0x88, 2, "empty data" }, { 0xc8, 2, "null" } };
    int err[5] = { 0 };
    for (int i = 0; i < 20; i++)
        for (int k = 0; k < 5; k++) {
            uint8_t f[64];
            int n = header(f, K[k].fc0 | K[k].fc1 << 8, test_mac);
            if (k == 0) { memcpy(f + n, PAIR_REPLY, sizeof(PAIR_REPLY)); n += sizeof(PAIR_REPLY); }
            if (k == 1) { memcpy(f + n, ASSOC_REPLY, sizeof(ASSOC_REPLY)); n += sizeof(ASSOC_REPLY); }
            if (k >= 2) { f[n++] = 0; f[n++] = 0; }
            if (k == 2) { memcpy(f + n, "\x0a\x20\x01\x03\x00\x01\x14", 7); n += 7; }
            err[k] += tx(f, n) != ESP_OK;
            vTaskDelay(pdMS_TO_TICKS(20));
        }
    for (int k = 0; k < 5; k++)
        say("#test %s: refused %d of 20", K[k].name, err[k]);
    say("#test done");
}

int on_statistics(char *b, int size)
{
    int n = snprintf(b, size, "rx %lu dropped %lu tx %lu refused %lu | connections %lu input %lu lost %lu | pauses over 20 ms %lu over 50 ms %lu | slowest reply %lu us",
        n_rx, n_drop, n_tx, n_txerr, n_conn, n_in, n_lost, n_hole20, n_hole50, max_reply_us);
    n_rx = n_drop = n_tx = n_txerr = n_conn = n_in = n_lost = n_hole20 = n_hole50 = max_reply_us = 0;
    return n < size ? n : size - 1;
}

void on_switch_off(void) { cmd_off = true; }

void on_vibration(int strong, int weak)
{
    want_l = strong; want_r = weak; hold = true;
}

static void radio(void *arg)
{
    frame_t f;
    while (1) {
        if (xQueueReceive(rx_queue, &f, 1) == pdTRUE)
            on_frame(&f);
        int64_t now = esp_timer_get_time();
        if (connected && now - last_rx > 500000)
            gone("link lost");
        if (usb_mode && !connected && now - gone_at > 10000000) {
            gamepad_stop();
            vTaskDelay(pdMS_TO_TICKS(100));
            esp_restart();                      // back to being a serial device
        }
        static int64_t pressed;
        if (!gpio_get_level(GPIO_NUM_0)) {
            pressed = pressed ? pressed : now;
        } else if (pressed) {
            cmd_pair |= now - pressed > 30000;
            pressed = 0;
        }
        if (cmd_pair) {
            cmd_pair = false; pairing = true; pair_until = now + 60000000; say("Spairing");
        }
        if (pair_until && now > pair_until) {
            pairing = false; pair_until = 0; say("Spairing ended");
        } else if (pair_until && !pairing && now - paired_at > 6000000) {
            pairing = true;                     // it did not come back, so offer again
        }
        if (cmd_test) {
            cmd_test = false; frame_test();
        }
        if (cmd_stats) {
            char b[256];
            cmd_stats = false;
            on_statistics(b, sizeof(b));
            say("#%s", b);
        }
    }
}

static void on_packet(void *buf, wifi_promiscuous_pkt_type_t type)
{
    const wifi_promiscuous_pkt_t *p = buf;
    int len = p->rx_ctrl.sig_len - 4;           // without the checksum

    if ((type != WIFI_PKT_MGMT && type != WIFI_PKT_DATA) || len < 24 || memcmp(p->payload + 4, mac, 6))
        return;
    n_rx++;
    frame_t f = { .t = esp_timer_get_time(), .rssi = p->rx_ctrl.rssi, .len = len > MAX_FRAME ? MAX_FRAME : len };
    memcpy(f.d, p->payload, f.len);
    if (xQueueSend(rx_queue, &f, 0) != pdTRUE)
        n_drop++;
}

static bool parse_mac(const char *s, uint8_t *m)
{
    unsigned v[6];
    if (sscanf(s, "%2x%2x%2x%2x%2x%2x", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) != 6)
        return false;
    for (int i = 0; i < 6; i++)
        m[i] = v[i];
    return true;
}

static void command(char *c)
{
    int l, r;
    bool known = true;
    if (c[0] == 'V' && sscanf(c + 1, "%d,%d", &l, &r) == 2) {
        want_l = l < 0 ? 0 : l > 100 ? 100 : l; want_r = r < 0 ? 0 : r > 100 ? 100 : r;
        want_at = esp_timer_get_time();
    } else if (c[0] == 'P') {
        cmd_pair = true;
    } else if (c[0] == 'K' && parse_mac(c + 1, pad)) {
        say("#only pad %s", c + 1);
    } else if (c[0] == 'k' && parse_mac(c + 1, pad)) {
        known = false;                          // like K, but still becomes a gamepad (for tests)
    } else if (c[0] == 'i' && atoi(c + 1) > 0) {
        idle_limit = atoi(c + 1) * 1000000LL;   // for tests
        known = false;
    } else if (c[0] == 'T' && parse_mac(c + 1, test_mac)) {
        cmd_test = true;
    } else if (c[0] == '?') {
        say(connected ? "Sconnected" : "Swaiting");
        cmd_stats = true;
    } else {
        known = false;                          // system programs probe serial devices with other text
    }
    serial_mode |= known;
}

void app_main(void)
{
    usb_serial_jtag_driver_config_t usb = { .tx_buffer_size = 8192, .rx_buffer_size = 512 };
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb));
    esp_log_level_set("*", ESP_LOG_NONE);
    if (nvs_flash_init() != ESP_OK) {
        nvs_flash_erase();
        nvs_flash_init();
    }
    gpio_set_direction(GPIO_NUM_0, GPIO_MODE_INPUT);
    gpio_set_pull_mode(GPIO_NUM_0, GPIO_PULLUP_ONLY);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    rx_queue = xQueueCreate(32, sizeof(frame_t));
    remember_pad(false);

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));          // never connects; answers for its address
    ESP_ERROR_CHECK(esp_wifi_set_mac(WIFI_IF_STA, mac));
    ESP_ERROR_CHECK(esp_wifi_start());
    esp_err_t e1 = esp_wifi_set_ps(WIFI_PS_NONE);
    esp_err_t e2 = esp_wifi_config_80211_tx_rate(WIFI_IF_STA, WIFI_PHY_RATE_6M);
    wifi_promiscuous_filter_t some = { .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT | WIFI_PROMIS_FILTER_MASK_DATA };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&some));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(on_packet));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_wifi_set_channel(CHANNEL, WIFI_SECOND_CHAN_NONE));

    xTaskCreatePinnedToCore(radio, "radio", 6144, NULL, configMAX_PRIORITIES - 2, NULL, 1);
    esp_timer_handle_t t;
    const esp_timer_create_args_t a = { .callback = beacon, .name = "beacon" };
    ESP_ERROR_CHECK(esp_timer_create(&a, &t));
    ESP_ERROR_CHECK(esp_timer_start_periodic(t, BEACON_US));
    say("#adapter ready, ps %s rate %s", esp_err_to_name(e1), esp_err_to_name(e2));

    char line[40];
    int n = 0;
    uint8_t b;
    while (1) {
        if (want_usb && !usb_mode) {            // only this task reads the serial connection, so it closes it
            usb_mode = true;                    // nobody writes to it from here on
            vTaskDelay(pdMS_TO_TICKS(20));
            usb_serial_jtag_driver_uninstall();
            gamepad_start();
        }
        if (usb_mode) {
            vTaskDelay(1000);
            continue;
        }
        if (usb_serial_jtag_read_bytes(&b, 1, pdMS_TO_TICKS(100)) != 1)
            continue;
        if (b == '\n') {
            line[n] = 0;
            command(line);
            n = 0;
        } else if (n < (int)sizeof(line) - 1) {
            line[n++] = b;
        }
    }
}
