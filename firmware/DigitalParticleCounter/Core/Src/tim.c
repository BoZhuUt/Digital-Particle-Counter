#include "tim.h"

static TIM_HandleTypeDef sample_timer, gate_timer, count_timer;

uint32_t DPC_TIM_ClockHz(void)
{
  uint32_t apb1 = HAL_RCC_GetPCLK1Freq();
  if (RCC->D2CFGR & RCC_D2CFGR_D2PPRE1) apb1 *= 2U;
  uint32_t apb2 = HAL_RCC_GetPCLK2Freq();
  if (RCC->D2CFGR & RCC_D2CFGR_D2PPRE2) apb2 *= 2U;
  return apb1 == apb2 ? apb1 : 0U;
}

HAL_StatusTypeDef DPC_Board_TIM_Init(void)
{
  TIM_OC_InitTypeDef pwm = {0};
  TIM_MasterConfigTypeDef master = {0};
  TIM_SlaveConfigTypeDef slave = {0};
  __HAL_RCC_TIM1_CLK_ENABLE();
  __HAL_RCC_TIM2_CLK_ENABLE();
  __HAL_RCC_TIM5_CLK_ENABLE();

  sample_timer.Instance = TIM1;
  sample_timer.Init.Prescaler = 0;
  sample_timer.Init.CounterMode = TIM_COUNTERMODE_UP;
  sample_timer.Init.Period = 199;
  sample_timer.Init.ClockDivision = TIM_CLOCKDIVISION_DIV1;
  sample_timer.Init.RepetitionCounter = 0;
  sample_timer.Init.AutoReloadPreload = TIM_AUTORELOAD_PRELOAD_DISABLE;
  if (HAL_TIM_PWM_Init(&sample_timer) != HAL_OK) return HAL_ERROR;
  pwm.OCMode = TIM_OCMODE_PWM2;
  pwm.Pulse = 100;
  pwm.OCPolarity = TIM_OCPOLARITY_HIGH;
  pwm.OCNPolarity = TIM_OCNPOLARITY_HIGH;
  pwm.OCFastMode = TIM_OCFAST_DISABLE;
  pwm.OCIdleState = TIM_OCIDLESTATE_RESET;
  pwm.OCNIdleState = TIM_OCNIDLESTATE_RESET;
  if (HAL_TIM_PWM_ConfigChannel(&sample_timer, &pwm, TIM_CHANNEL_1) != HAL_OK) return HAL_ERROR;
  master.MasterOutputTrigger = TIM_TRGO_OC1REF;
  master.MasterOutputTrigger2 = TIM_TRGO2_RESET;
  master.MasterSlaveMode = TIM_MASTERSLAVEMODE_DISABLE;
  if (HAL_TIMEx_MasterConfigSynchronization(&sample_timer, &master) != HAL_OK) return HAL_ERROR;
  /* RM0433: TIM1 ITR1 = TIM2 TRGO. TIM2 is the finite window. */
  slave.SlaveMode = TIM_SLAVEMODE_GATED;
  slave.InputTrigger = TIM_TS_ITR1;
  if (HAL_TIM_SlaveConfigSynchro(&sample_timer, &slave) != HAL_OK) return HAL_ERROR;

  gate_timer.Instance = TIM2;
  gate_timer.Init.Prescaler = 0;
  gate_timer.Init.CounterMode = TIM_COUNTERMODE_UP;
  gate_timer.Init.Period = 20000000;
  gate_timer.Init.ClockDivision = TIM_CLOCKDIVISION_DIV1;
  gate_timer.Init.AutoReloadPreload = TIM_AUTORELOAD_PRELOAD_DISABLE;
  if (HAL_TIM_PWM_Init(&gate_timer) != HAL_OK) return HAL_ERROR;
  pwm.Pulse = 1;
  if (HAL_TIM_PWM_ConfigChannel(&gate_timer, &pwm, TIM_CHANNEL_1) != HAL_OK) return HAL_ERROR;
  if (HAL_TIMEx_MasterConfigSynchronization(&gate_timer, &master) != HAL_OK) return HAL_ERROR;
  SET_BIT(TIM2->CR1, TIM_CR1_OPM);

  count_timer.Instance = TIM5;
  count_timer.Init.Prescaler = 0;
  count_timer.Init.CounterMode = TIM_COUNTERMODE_UP;
  count_timer.Init.Period = 0xFFFFFFFFUL;
  count_timer.Init.ClockDivision = TIM_CLOCKDIVISION_DIV1;
  count_timer.Init.AutoReloadPreload = TIM_AUTORELOAD_PRELOAD_DISABLE;
  if (HAL_TIM_Base_Init(&count_timer) != HAL_OK) return HAL_ERROR;
  /* RM0433: TIM5 ITR0 = TIM1 TRGO; count the actual ADC trigger edges. */
  slave.SlaveMode = TIM_SLAVEMODE_EXTERNAL1;
  slave.InputTrigger = TIM_TS_ITR0;
  if (HAL_TIM_SlaveConfigSynchro(&count_timer, &slave) != HAL_OK) return HAL_ERROR;
  return HAL_OK;
}

void DPC_TIM_Stop(void)
{
  CLEAR_BIT(TIM2->CR1, TIM_CR1_CEN);
  CLEAR_BIT(TIM1->CR1, TIM_CR1_CEN);
  CLEAR_BIT(TIM5->CR1, TIM_CR1_CEN);
  HAL_TIM_PWM_Stop(&gate_timer, TIM_CHANNEL_1);
  HAL_TIM_PWM_Stop(&sample_timer, TIM_CHANNEL_1);
  HAL_TIM_Base_Stop(&count_timer);
}

HAL_StatusTypeDef DPC_TIM_Prepare(uint32_t rate, uint32_t count)
{
  uint32_t clock = DPC_TIM_ClockHz();
  if (!clock || !rate || clock % rate) return HAL_ERROR;
  uint32_t period = clock / rate;
  uint64_t window = (uint64_t)period * count;
  if (period < 4 || period > 65536U || window > 0xFFFFFFFFUL) return HAL_ERROR;
  DPC_TIM_Stop();
  __HAL_TIM_SET_COUNTER(&sample_timer, 0);
  __HAL_TIM_SET_AUTORELOAD(&sample_timer, period - 1U);
  __HAL_TIM_SET_COMPARE(&sample_timer, TIM_CHANNEL_1, period / 2U);
  HAL_TIM_GenerateEvent(&sample_timer, TIM_EVENTSOURCE_UPDATE);
  __HAL_TIM_CLEAR_FLAG(&sample_timer, TIM_FLAG_UPDATE);
  __HAL_TIM_SET_COUNTER(&gate_timer, 0);
  __HAL_TIM_SET_AUTORELOAD(&gate_timer, (uint32_t)window);
  __HAL_TIM_SET_COMPARE(&gate_timer, TIM_CHANNEL_1, 1);
  SET_BIT(TIM2->CR1, TIM_CR1_OPM);
  HAL_TIM_GenerateEvent(&gate_timer, TIM_EVENTSOURCE_UPDATE);
  __HAL_TIM_CLEAR_FLAG(&gate_timer, TIM_FLAG_UPDATE);
  __HAL_TIM_SET_COUNTER(&count_timer, 0);
  HAL_TIM_GenerateEvent(&count_timer, TIM_EVENTSOURCE_UPDATE);
  __HAL_TIM_CLEAR_FLAG(&count_timer, TIM_FLAG_UPDATE);
  return HAL_OK;
}

HAL_StatusTypeDef DPC_TIM_Start(void)
{
  if (HAL_TIM_Base_Start(&count_timer) != HAL_OK) return HAL_ERROR;
  if (HAL_TIM_PWM_Start(&sample_timer, TIM_CHANNEL_1) != HAL_OK) return HAL_ERROR;
  return HAL_TIM_PWM_Start(&gate_timer, TIM_CHANNEL_1);
}
int DPC_TIM_GateDone(void) { return (TIM2->CR1 & TIM_CR1_CEN) == 0U; }
uint32_t DPC_TIM_TriggerCount(void) { return TIM5->CNT; }
