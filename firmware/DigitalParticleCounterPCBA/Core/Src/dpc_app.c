#include "dpc_app.h"
#include "dpc_board.h"
#include "dpc_adc.h"
#include "main.h"
#include "tim.h"
#include "usbd_cdc_if.h"
#include "usb_device.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RX_SIZE 1024U
#define LINE_SIZE 256U
#define FW_VERSION DPC_FW_VERSION
#define ACK_TIMEOUT_MS 5000U
extern USBD_HandleTypeDef hUsbDeviceFS;
static uint8_t rx_buffer[RX_SIZE];
static volatile uint16_t rx_head, rx_tail;
static volatile uint32_t rx_bytes, rx_overflows, tx_completed;
static volatile uint8_t rx_desync, tx_busy, usb_reset_pending;
static char line[LINE_SIZE], tx_buffer[768];
static uint16_t line_length;
static uint8_t line_overflow;
static volatile uint16_t tx_length;
static uint8_t capture_pending, wave_sending, frame_locked, wait_ack;
static uint32_t wave_offset, sequence, active_crc, send_started, ack_started;
static uint32_t last_send_ms, ack_count, nack_count, ack_timeouts;

void DPC_UsbReset(void)
{
  rx_head = rx_tail = 0;
  rx_desync = tx_busy = 0;
  tx_length = 0;
  usb_reset_pending = 1;
}
void DPC_UsbReceive(const uint8_t *data, uint32_t length)
{
  uint16_t head = rx_head;
  uint16_t available = (uint16_t)((rx_tail - head - 1U) & (RX_SIZE - 1U));
  rx_bytes += length;
  if (length > available) { rx_overflows++; rx_desync = 1; return; }
  for (uint32_t i = 0; i < length; i++) {
    rx_buffer[head] = data[i];
    head = (head + 1U) & (RX_SIZE - 1U);
  }
  __DMB();
  rx_head = head;
}
void DPC_UsbTransmitComplete(void) { tx_completed++; tx_busy = 0; }
static uint32_t usb_clock_hz(void)
{
  PLL3_ClocksTypeDef clocks;
  if (__HAL_RCC_GET_USB_SOURCE() != RCC_USBCLKSOURCE_PLL3 ||
      __HAL_RCC_GET_FLAG(RCC_FLAG_PLL3RDY) == RESET) return 0;
  HAL_RCCEx_GetPLL3ClockFreq(&clocks);
  return clocks.PLL3_Q_Frequency;
}
static void release_frame(void)
{
  frame_locked = wait_ack = capture_pending = wave_sending = 0;
}
static int transmit(uint8_t *data, uint16_t length)
{
  uint32_t primask = __get_PRIMASK();
  __disable_irq();
  tx_busy = 1;
  uint8_t result = CDC_Transmit_FS(data, length);
  if (result != USBD_OK) tx_busy = 0;
  __set_PRIMASK(primask);
  return result == USBD_OK;
}
static void handle_line(void)
{
  int length;
  if (line_overflow) {
    length = snprintf(tx_buffer, sizeof(tx_buffer), "ERR LINE_TOO_LONG\r\n");
  } else if (!strcmp(line, "PING")) {
    length = snprintf(tx_buffer, sizeof(tx_buffer), "PONG\r\n");
  } else if (!strcmp(line, "INFO")) {
    length = snprintf(tx_buffer, sizeof(tx_buffer),
      "{\"firmware\":\"%s\",\"protocol\":2,\"board\":\"DPC-PCBA-V0.1\","
      "\"reference_nominal_v\":3.0,\"device_id\":%lu,\"revision_id\":%lu,\"sysclk_hz\":%lu,"
      "\"hclk_hz\":%lu,\"usb_clock_hz\":%lu,\"adc_enabled\":%s,"
      "\"adc_clock_hz\":%lu,\"max_samples\":%u,\"ack_timeout_ms\":%u}\r\n",
      FW_VERSION, (unsigned long)HAL_GetDEVID(), (unsigned long)HAL_GetREVID(),
      (unsigned long)HAL_RCC_GetSysClockFreq(), (unsigned long)HAL_RCC_GetHCLKFreq(),
      (unsigned long)usb_clock_hz(), DPC_ADC_Ready() ? "true" : "false",
      (unsigned long)DPC_ADC_ClockHz(), DPC_MAX_SAMPLES, ACK_TIMEOUT_MS);
  } else if (!strcmp(line, "STATS")) {
    length = snprintf(tx_buffer, sizeof(tx_buffer),
      "{\"uptime_ms\":%lu,\"rx_bytes\":%lu,\"rx_overflows\":%lu,\"tx_completed\":%lu,"
      "\"ack_count\":%lu,\"nack_count\":%lu,\"ack_timeouts\":%lu,\"wait_ack\":%u}\r\n",
      (unsigned long)HAL_GetTick(), (unsigned long)rx_bytes, (unsigned long)rx_overflows,
      (unsigned long)tx_completed, (unsigned long)ack_count, (unsigned long)nack_count,
      (unsigned long)ack_timeouts, wait_ack);
  } else if (!strncmp(line, "CAPTURE ", 8)) {
    char *end;
    unsigned long rate = strtoul(line + 8, &end, 10);
    unsigned long count = DPC_MAX_SAMPLES;
    if (*end == ' ') count = strtoul(end + 1, &end, 10);
    if (frame_locked) {
      length = snprintf(tx_buffer, sizeof(tx_buffer), "ERR WAIT_ACK %lu\r\n", (unsigned long)sequence);
    } else if (end != line + 8 && *end == '\0' && DPC_ADC_Start(rate, count)) {
      sequence++;
      frame_locked = capture_pending = 1;
      length = 0;
    } else {
      length = snprintf(tx_buffer, sizeof(tx_buffer), "ERR CAPTURE_START %lu\r\n", (unsigned long)DPC_ADC_Error());
    }
  } else if (!strncmp(line, "ACK ", 4)) {
    unsigned long seq, crc;
    char extra;
    if (sscanf(line + 4, "%lu %lu %c", &seq, &crc, &extra) == 2 &&
        wait_ack && seq == sequence && crc == active_crc) {
      uint32_t waited = HAL_GetTick() - ack_started;
      release_frame();
      ack_count++;
      length = snprintf(tx_buffer, sizeof(tx_buffer),
        "{\"type\":\"ack\",\"sequence\":%lu,\"usb_send_ms\":%lu,\"ack_wait_ms\":%lu}\r\n",
        seq, (unsigned long)last_send_ms, (unsigned long)waited);
    } else length = snprintf(tx_buffer, sizeof(tx_buffer), "ERR ACK_MISMATCH\r\n");
  } else if (!strncmp(line, "NACK ", 5)) {
    unsigned long seq;
    char extra;
    if (sscanf(line + 5, "%lu %c", &seq, &extra) == 1 && wait_ack && seq == sequence) {
      release_frame(); nack_count++;
      length = snprintf(tx_buffer, sizeof(tx_buffer), "OK NACK %lu\r\n", seq);
    } else length = snprintf(tx_buffer, sizeof(tx_buffer), "ERR NO_FRAME\r\n");
  } else if (!strncmp(line, "FRAMECHECK ", 11)) {
    unsigned long seq;
    char extra;
    if (sscanf(line + 11, "%lu %c", &seq, &extra) == 1 && wait_ack && seq == sequence) {
      length = snprintf(tx_buffer, sizeof(tx_buffer),
        "{\"type\":\"framecheck\",\"sequence\":%lu,\"crc32\":%lu}\r\n",
        seq, (unsigned long)DPC_ADC_Crc32());
    } else length = snprintf(tx_buffer, sizeof(tx_buffer), "ERR NO_FRAME\r\n");
  } else if (!strcmp(line, "ABORT")) {
    release_frame(); DPC_ADC_Cancel();
    length = snprintf(tx_buffer, sizeof(tx_buffer), "OK ABORT\r\n");
  } else if (!strncmp(line, "ECHO ", 5)) {
    length = snprintf(tx_buffer, sizeof(tx_buffer), "%s\r\n", line + 5);
  } else if (!strcmp(line, "HELP")) {
    length = snprintf(tx_buffer, sizeof(tx_buffer), "PING INFO STATS CAPTURE <rate> [count] ACK <seq> <crc> NACK <seq> FRAMECHECK <seq> ABORT ECHO <text>\r\n");
  } else length = snprintf(tx_buffer, sizeof(tx_buffer), "ERR UNKNOWN_COMMAND\r\n");
  tx_length = length > 0 && (unsigned)length < sizeof(tx_buffer) ? (uint16_t)length : 0;
}

void DPC_Poll(void)
{
  if (usb_reset_pending) {
    DPC_ADC_Cancel();
    release_frame();
    line_length = line_overflow = 0;
    usb_reset_pending = 0;
  }
  DPC_ADC_Poll();
  static uint32_t heartbeat;
  uint32_t now = HAL_GetTick();
  if ((uint32_t)(now - heartbeat) >= 500U) {
    heartbeat = now;
    HAL_GPIO_TogglePin(GPIOB, DPC_LED_RUN);
  }
  HAL_GPIO_WritePin(GPIOB, DPC_LED_USB,
    hUsbDeviceFS.dev_state == USBD_STATE_CONFIGURED ? GPIO_PIN_RESET : GPIO_PIN_SET);
  HAL_GPIO_WritePin(GPIOB, DPC_LED_ERROR,
    (!DPC_ADC_Ready() || DPC_ADC_State() == DPC_ADC_ERROR) ? GPIO_PIN_RESET : GPIO_PIN_SET);
  if (wait_ack && (uint32_t)(now - ack_started) > ACK_TIMEOUT_MS) {
    release_frame(); ack_timeouts++;
  }
  if (hUsbDeviceFS.dev_state != USBD_STATE_CONFIGURED || tx_busy) return;
  if (tx_length) {
    if (transmit((uint8_t *)tx_buffer, tx_length)) tx_length = 0;
    return;
  }
  if (capture_pending) {
    if (DPC_ADC_State() == DPC_ADC_DONE) {
      active_crc = DPC_ADC_Crc32();
      int length = snprintf(tx_buffer, sizeof(tx_buffer),
        "{\"type\":\"waveform\",\"protocol\":2,\"sequence\":%lu,\"sample_rate_hz\":%lu,"
        "\"samples\":%lu,\"adc_bits\":16,\"bytes\":%lu,\"crc32\":%lu,"
        "\"adc_error\":%lu,\"dma_error\":%lu,\"adc_clock_hz\":%lu,"
        "\"trigger_count\":%lu,\"dma_segments\":%lu,\"duration_us\":%lu,\"acquire_ms\":%lu,"
        "\"timer_clock_hz\":%lu,\"ack_required\":true}\r\n",
        (unsigned long)sequence, (unsigned long)DPC_ADC_Rate(), (unsigned long)DPC_ADC_Count(),
        (unsigned long)DPC_ADC_Count() * 2U, (unsigned long)active_crc,
        (unsigned long)DPC_ADC_Error(), (unsigned long)DPC_DMA_Error(),
        (unsigned long)DPC_ADC_ClockHz(), (unsigned long)DPC_ADC_Triggers(),
        (unsigned long)DPC_ADC_Segments(), (unsigned long)(DPC_ADC_Count() * 1000000ULL / DPC_ADC_Rate()),
        (unsigned long)DPC_ADC_AcquireMs(), (unsigned long)DPC_TIM_ClockHz());
      tx_length = (uint16_t)length;
      wave_offset = 0;
      wave_sending = 1;
      capture_pending = 0;
      send_started = HAL_GetTick();
    } else if (DPC_ADC_State() == DPC_ADC_ERROR) {
      tx_length = (uint16_t)snprintf(tx_buffer, sizeof(tx_buffer), "ERR ADC %lu DMA %lu TRIG %lu SEG %lu\r\n",
        (unsigned long)DPC_ADC_Error(), (unsigned long)DPC_DMA_Error(),
        (unsigned long)DPC_ADC_Triggers(), (unsigned long)DPC_ADC_Segments());
      release_frame();
    }
    return;
  }
  if (wave_sending) {
    uint32_t bytes = DPC_ADC_Count() * 2U;
    if (wave_offset >= bytes) {
      wave_sending = 0;
      wait_ack = 1;
      ack_started = HAL_GetTick();
      last_send_ms = ack_started - send_started;
      return;
    }
    uint16_t size = bytes - wave_offset > 1024U ? 1024U : (uint16_t)(bytes - wave_offset);
    if (transmit((uint8_t *)DPC_ADC_Samples() + wave_offset, size)) wave_offset += size;
    return;
  }
  while (rx_tail != rx_head) {
    uint8_t ch = rx_buffer[rx_tail];
    rx_tail = (rx_tail + 1U) & (RX_SIZE - 1U);
    if (rx_desync) { line_length = 0; if (ch == '\n') rx_desync = 0; continue; }
    if (ch == '\r') continue;
    if (ch == '\n') {
      if (line_length || line_overflow) {
        line[line_length] = '\0'; handle_line(); line_length = 0; line_overflow = 0; return;
      }
    } else if (ch == 0 || line_length >= LINE_SIZE - 1U) line_overflow = 1;
    else if (!line_overflow) line[line_length++] = (char)ch;
  }
}
