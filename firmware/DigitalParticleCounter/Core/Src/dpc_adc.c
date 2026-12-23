#include "dpc_adc.h"
#include "adc.h"
#include "tim.h"

#define ERR_INIT     0x80000000UL
#define ERR_START    0x40000000UL
#define ERR_TIMER    0x20000000UL
#define ERR_TIMEOUT  0x10000000UL
#define ERR_COUNT    0x08000000UL
#define ERR_SEGMENT  0x04000000UL
#define ERR_GUARD    0x02000000UL
#define ERR_MEMORY   0x01000000UL

static struct {
  uint32_t before[8];
  uint16_t values[DPC_MAX_SAMPLES];
  uint32_t after[8];
} capture __attribute__((aligned(32)));
static volatile int state = DPC_ADC_IDLE;
static volatile uint32_t adc_error, dma_error, segments;
static uint32_t rate_hz, sample_count, block_count, started, triggers, acquire_ms;
static int initialized, stopped;

static int guards_ok(void)
{
  for (unsigned i = 0; i < 8; i++)
    if (capture.before[i] != (0xA55AF00DUL ^ i) ||
        capture.after[i] != (0x5AA50FF2UL ^ i)) return 0;
  return 1;
}

int DPC_ADC_Init(void)
{
  if (DPC_Board_ADC_Init() != HAL_OK || DPC_Board_TIM_Init() != HAL_OK) {
    adc_error = ERR_INIT;
    return 0;
  }
  initialized = HAL_ADCEx_Calibration_Start(&hadc1, ADC_CALIB_OFFSET_LINEARITY,
                                           ADC_SINGLE_ENDED) == HAL_OK;
  if (!initialized) adc_error = HAL_ADC_GetError(&hadc1) | ERR_INIT;
  return initialized;
}
int DPC_ADC_Ready(void) { return initialized; }
int DPC_ADC_State(void) { return state; }
uint32_t DPC_ADC_Error(void) { return adc_error; }
uint32_t DPC_DMA_Error(void) { return dma_error; }
uint32_t DPC_ADC_Rate(void) { return rate_hz; }
uint32_t DPC_ADC_Count(void) { return sample_count; }
uint32_t DPC_ADC_Triggers(void) { return triggers; }
uint32_t DPC_ADC_Segments(void) { return segments; }
uint32_t DPC_ADC_AcquireMs(void) { return acquire_ms; }
const uint16_t *DPC_ADC_Samples(void) { return capture.values; }
uint32_t DPC_ADC_ClockHz(void)
{
  uint32_t hz = HAL_RCCEx_GetPeriphCLKFreq(RCC_PERIPHCLK_ADC);
  if (HAL_GetREVID() > REV_ID_Y) hz /= 2U;
  return hz;
}

void DPC_ADC_Cancel(void)
{
  if (!initialized) return;
  DPC_TIM_Stop();
  HAL_ADC_Stop_DMA(&hadc1);
  state = DPC_ADC_IDLE;
  stopped = 1;
}

static void dma_error_callback(DMA_HandleTypeDef *dma)
{
  DPC_TIM_Stop();
  dma_error |= HAL_DMA_GetError(dma);
  adc_error |= HAL_ADC_ERROR_DMA;
  state = DPC_ADC_ERROR;
}
static void segment_0(DMA_HandleTypeDef *dma)
{
  (void)dma;
  if (segments != 0U) {
    adc_error |= ERR_SEGMENT;
    DPC_TIM_Stop();
    state = DPC_ADC_ERROR;
  }
  segments++;
}
static void segment_1(DMA_HandleTypeDef *dma)
{
  (void)dma;
  if (segments != 1U) {
    adc_error |= ERR_SEGMENT;
    DPC_TIM_Stop();
    state = DPC_ADC_ERROR;
  }
  segments++;
  __DMB();
}

int DPC_ADC_Start(uint32_t rate, uint32_t count)
{
  if (!initialized || state == DPC_ADC_RUNNING) return 0;
  if (count != DPC_SHORT_SAMPLES && count != DPC_MAX_SAMPLES) return 0;
  if (rate != 100000U && rate != 250000U && rate != 500000U && rate != 1000000U) return 0;
  DPC_TIM_Stop();
  HAL_ADC_Stop_DMA(&hadc1);
  adc_error = dma_error = segments = triggers = acquire_ms = 0;
  rate_hz = rate;
  sample_count = count;
  block_count = count / 2U;
  stopped = 0;
  uintptr_t address = (uintptr_t)capture.values;
  if (address < 0x24000000UL || address + sizeof(capture.values) > 0x24080000UL ||
      (SCB->CCR & SCB_CCR_DC_Msk)) {
    adc_error = ERR_MEMORY;
    state = DPC_ADC_ERROR;
    return 0;
  }
  for (unsigned i = 0; i < 8; i++) {
    capture.before[i] = 0xA55AF00DUL ^ i;
    capture.after[i] = 0x5AA50FF2UL ^ i;
  }
  if (DPC_TIM_Prepare(rate, count) != HAL_OK) {
    adc_error = ERR_TIMER;
    state = DPC_ADC_ERROR;
    return 0;
  }
  state = DPC_ADC_RUNNING;
  DMA_HandleTypeDef *dma = hadc1.DMA_Handle;
  /* Arm ADC with the stock HAL sequence, then change the waiting stream to DBM.
     Timer gating stays closed throughout, so no ADC request can race this setup. */
  if (HAL_ADC_Start_DMA(&hadc1, (uint32_t *)capture.values, block_count) != HAL_OK ||
      HAL_DMA_Abort(dma) != HAL_OK) {
    adc_error = HAL_ADC_GetError(&hadc1) | ERR_START;
    state = DPC_ADC_ERROR;
    return 0;
  }
  CLEAR_BIT(((DMA_Stream_TypeDef *)dma->Instance)->CR, DMA_SxCR_CT | DMA_SxCR_DBM);
  dma->XferCpltCallback = segment_0;
  dma->XferM1CpltCallback = segment_1;
  dma->XferHalfCpltCallback = NULL;
  dma->XferM1HalfCpltCallback = NULL;
  dma->XferErrorCallback = dma_error_callback;
  if (HAL_DMAEx_MultiBufferStart_IT(dma, (uint32_t)&ADC1->DR,
        (uint32_t)capture.values, (uint32_t)&capture.values[block_count], block_count) != HAL_OK) {
    dma_error = HAL_DMA_GetError(dma);
    adc_error = ERR_START;
    state = DPC_ADC_ERROR;
    return 0;
  }
  started = HAL_GetTick();
  if (DPC_TIM_Start() != HAL_OK) {
    adc_error = ERR_TIMER;
    DPC_TIM_Stop();
    state = DPC_ADC_ERROR;
    return 0;
  }
  return 1;
}

void HAL_ADC_ErrorCallback(ADC_HandleTypeDef *adc)
{
  if (adc->Instance == ADC1) {
    DPC_TIM_Stop();
    adc_error |= HAL_ADC_GetError(adc);
    dma_error |= HAL_DMA_GetError(adc->DMA_Handle);
    state = DPC_ADC_ERROR;
  }
}
void DPC_ADC_Poll(void)
{
  if (state == DPC_ADC_RUNNING) {
    if (segments == 2U && DPC_TIM_GateDone()) {
      triggers = DPC_TIM_TriggerCount();
      DMA_Stream_TypeDef *stream = (DMA_Stream_TypeDef *)hadc1.DMA_Handle->Instance;
      if (triggers != sample_count || stream->NDTR != block_count ||
          (stream->CR & DMA_SxCR_CT)) adc_error |= ERR_COUNT;
      if (!guards_ok()) adc_error |= ERR_GUARD;
      acquire_ms = HAL_GetTick() - started;
      state = adc_error ? DPC_ADC_ERROR : DPC_ADC_DONE;
    } else if ((uint32_t)(HAL_GetTick() - started) > sample_count * 1000U / rate_hz + 250U) {
      triggers = DPC_TIM_TriggerCount();
      adc_error |= ERR_TIMEOUT;
      state = DPC_ADC_ERROR;
    }
  }
  if ((state == DPC_ADC_DONE || state == DPC_ADC_ERROR) && !stopped) {
    DPC_TIM_Stop();
    adc_error |= HAL_ADC_GetError(&hadc1);
    dma_error |= HAL_DMA_GetError(hadc1.DMA_Handle);
    if (HAL_ADC_Stop_DMA(&hadc1) != HAL_OK) adc_error |= ERR_START;
    if (adc_error || dma_error) state = DPC_ADC_ERROR;
    stopped = 1;
  }
}
uint32_t DPC_ADC_Crc32(void)
{
  static const uint32_t table[16] = {
    0x00000000,0x1DB71064,0x3B6E20C8,0x26D930AC,
    0x76DC4190,0x6B6B51F4,0x4DB26158,0x5005713C,
    0xEDB88320,0xF00F9344,0xD6D6A3E8,0xCB61B38C,
    0x9B64C2B0,0x86D3D2D4,0xA00AE278,0xBDBDF21C
  };
  uint32_t crc = 0xFFFFFFFFUL;
  const uint8_t *bytes = (const uint8_t *)capture.values;
  for (uint32_t i = 0; i < sample_count * 2U; i++) {
    crc ^= bytes[i];
    crc = (crc >> 4) ^ table[crc & 15U];
    crc = (crc >> 4) ^ table[crc & 15U];
  }
  return ~crc;
}
