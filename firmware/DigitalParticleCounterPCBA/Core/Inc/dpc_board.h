#ifndef DPC_BOARD_H
#define DPC_BOARD_H
#include "stm32h7xx_hal.h"
#define DPC_BOARD_ID "DPC-PCBA-V0.1"
#define DPC_FW_VERSION "0.4.0-pcba"
#define DPC_LED_RUN GPIO_PIN_14
#define DPC_LED_USB GPIO_PIN_12
#define DPC_LED_ERROR GPIO_PIN_13
#define DPC_LED_ALL (DPC_LED_RUN | DPC_LED_USB | DPC_LED_ERROR)
#endif
