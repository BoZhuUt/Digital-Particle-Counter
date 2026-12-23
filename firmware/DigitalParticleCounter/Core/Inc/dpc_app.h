#ifndef DPC_APP_H
#define DPC_APP_H
#include <stdint.h>
void DPC_Poll(void);
void DPC_UsbReceive(const uint8_t *data, uint32_t length);
void DPC_UsbReset(void);
void DPC_UsbTransmitComplete(void);
#endif
