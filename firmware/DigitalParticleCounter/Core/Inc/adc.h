#ifndef DPC_BOARD_ADC_H
#define DPC_BOARD_ADC_H
#include "stm32h7xx_hal.h"
extern ADC_HandleTypeDef hadc1;
HAL_StatusTypeDef DPC_Board_ADC_Init(void);
#endif
