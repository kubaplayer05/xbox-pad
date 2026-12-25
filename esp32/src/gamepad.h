// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdbool.h>
#include <stdint.h>
// The USB side: a wired Xbox 360 controller, which Linux (xpad) and Windows support out of the box.
void gamepad_start(void);                       // takes the USB port over from the serial connection
void gamepad_stop(void);
void gamepad_input(const uint8_t *gip);         // the 14 bytes of the pad's own input report
void gamepad_guide(bool down);
void gamepad_release(void);
extern void on_vibration(int strong, int weak); // 0-100, stays until the next call
extern int on_statistics(char *buf, int size);
extern void on_switch_off(void);
