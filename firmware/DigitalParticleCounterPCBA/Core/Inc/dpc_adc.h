#ifndef DPC_ADC_H
#define DPC_ADC_H
#include <stdint.h>
#define DPC_MAX_SAMPLES 100000U
#define DPC_SHORT_SAMPLES 4096U
enum { DPC_ADC_IDLE, DPC_ADC_RUNNING, DPC_ADC_DONE, DPC_ADC_ERROR };
int DPC_ADC_Init(void);
int DPC_ADC_Start(uint32_t rate, uint32_t count);
void DPC_ADC_Poll(void);
void DPC_ADC_Cancel(void);
int DPC_ADC_Ready(void);
int DPC_ADC_State(void);
uint32_t DPC_ADC_Error(void);
uint32_t DPC_DMA_Error(void);
uint32_t DPC_ADC_ClockHz(void);
uint32_t DPC_ADC_Rate(void);
uint32_t DPC_ADC_Count(void);
uint32_t DPC_ADC_Triggers(void);
uint32_t DPC_ADC_Segments(void);
uint32_t DPC_ADC_AcquireMs(void);
uint32_t DPC_ADC_Crc32(void);
const uint16_t *DPC_ADC_Samples(void);
#endif
