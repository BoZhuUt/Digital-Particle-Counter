#ifndef DPC_BOARD_TIM_H
#define DPC_BOARD_TIM_H
#include "stm32h7xx_hal.h"
HAL_StatusTypeDef DPC_Board_TIM_Init(void);
HAL_StatusTypeDef DPC_TIM_Prepare(uint32_t rate, uint32_t count);
HAL_StatusTypeDef DPC_TIM_Start(void);
void DPC_TIM_Stop(void);
int DPC_TIM_GateDone(void);
uint32_t DPC_TIM_TriggerCount(void);
uint32_t DPC_TIM_ClockHz(void);
#endif
