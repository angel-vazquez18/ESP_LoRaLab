#include "sound.h"

#include <Arduino.h>
#include <driver/gpio.h>
#include <driver/i2s_std.h>
#include <driver/pulse_cnt.h>
#include <soc/gpio_struct.h>
#include <soc/gpio_sig_map.h>
#include <soc/gpio_periph.h>
#include <soc/io_mux_reg.h>
#include <algorithm>
#include <esp_timer.h>
#include <math.h>

#include "pins.h"

namespace Sound {
namespace {
constexpr size_t kRate = 8000;
constexpr size_t kSamples = 3 * kRate;
constexpr size_t kFrames = 160;  // 20 ms per stereo DMA descriptor
constexpr size_t kDescriptors = 6;
constexpr uint32_t kTimeoutMs = 250;
static_assert(kSamples % kFrames == 0, "Use complete DMA descriptors");
static_assert(Pins::MIC_BCLK == 4 && Pins::MIC_WS == 6 && Pins::MIC_SD == 38 &&
              Pins::SPK_BCLK == 40 && Pins::SPK_WS == 41 &&
              Pins::SPK_DOUT == 47 && Pins::SPK_SD == 48, "C5 audio pins required");

i2s_chan_handle_t mic = nullptr;
i2s_chan_handle_t speaker = nullptr;
volatile uint32_t rxOverflows = 0;
uint32_t startupChanges[2];
uint32_t warmChanges[2];
bool clocksSafe;
bool check(esp_err_t err, const char* operation);

// Before routing I2S, use *only* weak internal pulls. A clamped clock
// or millisecond-scale load is a reason to leave that bus as inputs.
constexpr gpio_num_t micPads[] = {Pins::MIC_BCLK, Pins::MIC_WS, Pins::MIC_SD};
struct PadTest {
  uint32_t rise, fall;
  unsigned highMask, lowMask;
};
PadTest probe[3];

static unsigned readPads() {
  unsigned value = 0;
  for (unsigned i = 0; i < 3; ++i)
    value |= unsigned(gpio_get_level(micPads[i])) << i;
  return value;
}

static uint32_t weakTransition(gpio_num_t pin, bool high) {
  const uint32_t budget = 15000u * getCpuFrequencyMhz();
  const uint32_t start = ESP.getCycleCount();
  REG_SET_BITS(GPIO_PIN_MUX_REG[pin], high ? FUN_PU : FUN_PD, FUN_PU | FUN_PD);
  while (gpio_get_level(pin) != int(high)) {
    if (ESP.getCycleCount() - start > budget) return UINT32_MAX;
  }
  return ESP.getCycleCount() - start;
}

static bool checkPads() {
  for (auto pin : micPads) {
    if (!check(gpio_set_direction(pin, GPIO_MODE_INPUT), "input only") ||
        !check(gpio_set_pull_mode(pin, GPIO_PULLDOWN_ONLY), "initial bias")) return false;
  }
  delay(25);
  bool safe = true;
  for (unsigned i = 0; i < 3; ++i) {
    uint32_t up[7], down[7];
    for (int k = 0; k < 7; ++k) {
      up[k] = weakTransition(micPads[i], true);
      delay(2);
      probe[i].highMask = readPads();
      down[k] = weakTransition(micPads[i], false);
      delay(2);
      probe[i].lowMask = readPads();
    }
    std::sort(up, up+7);
    std::sort(down, down+7);
    probe[i].rise = up[3];
    probe[i].fall = down[3];
    if (i < 2 && (up[3] > 100u * getCpuFrequencyMhz() ||
        down[3] > 100u * getCpuFrequencyMhz() ||
        (probe[i].highMask & 3u) != (1u << i) || (probe[i].lowMask & 3u))) safe = false;
  }
  return safe;
}

bool IRAM_ATTR overflow(i2s_chan_handle_t, i2s_event_data_t*, void*) {
  rxOverflows = rxOverflows + 1;
  return false;
}

bool check(esp_err_t err, const char* operation) {
  if (err == ESP_OK) return true;
  Serial.printf("SOUND ERROR %s %s\n", operation, esp_err_to_name(err));
  return false;
}

bool openChannel(bool input, i2s_chan_handle_t& handle, uint32_t rate = kRate) {
  i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(
      input ? I2S_NUM_0 : I2S_NUM_1, I2S_ROLE_MASTER);
  channel.dma_desc_num = kDescriptors;
  channel.dma_frame_num = kFrames;
  channel.auto_clear_after_cb = !input;
  if (!check(i2s_new_channel(&channel, input ? nullptr : &handle,
                             input ? &handle : nullptr), "allocate")) return false;

  // Two Philips-format 32-bit slots per frame keep both buses at 512 kHz.
  const i2s_std_config_t config = {
      .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(rate),
      .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(
          I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO),
      .gpio_cfg = {
          .mclk = I2S_GPIO_UNUSED,
          .bclk = input ? Pins::MIC_BCLK : Pins::SPK_BCLK,
          .ws = input ? Pins::MIC_WS : Pins::SPK_WS,
          .dout = input ? I2S_GPIO_UNUSED : Pins::SPK_DOUT,
          .din = input ? Pins::MIC_SD : I2S_GPIO_UNUSED,
          .invert_flags = {},
      },
  };
  i2s_event_callbacks_t events = {};
  events.on_recv_q_ovf = overflow;
  if (!check(i2s_channel_init_std_mode(handle, &config), "configure") ||
      (input && !check(i2s_channel_register_event_callback(handle, &events, nullptr),
                       "RX events")) ||
      !check(i2s_channel_enable(handle), "start")) {
    i2s_del_channel(handle);
    handle = nullptr;
    return false;
  }
  return true;
}

using StereoBlock = int32_t[2 * kFrames];

bool readBlock(StereoBlock& block) {
  size_t bytes = 0;
  return check(i2s_channel_read(mic, block, sizeof(block), &bytes, kTimeoutMs),
               "read") && bytes == sizeof(block);
}

bool writeBlock(const StereoBlock& block) {
  size_t bytes = 0;
  return check(i2s_channel_write(speaker, block, sizeof(block), &bytes, kTimeoutMs),
               "write") && bytes == sizeof(block);
}

// 160 ms silence, six 400 ms alternating bursts, 440 ms silence.
int32_t testSample(size_t index) {
  constexpr size_t lead = 1280, burst = 3200, ramp = 80;
  if (index < lead || index >= lead + 6 * burst) return 0;
  const size_t n = index - lead;
  const size_t position = n % burst;
  const size_t edge = position < burst / 2 ? position : burst - 1 - position;
  const float gain = edge < ramp ? static_cast<float>(edge) / ramp : 1.0f;
  const float hz = (n / burst) % 2 == 0 ? 750.0f : 1250.0f;
  return lroundf(3000.0f * gain * sinf(6.28318530718f * hz * position / kRate));
}

// IDF 5.5 appends the PCNT input route to an existing I2S pad. Do not
// reconfigure GPIO direction or reset the mux, even during cleanup.
class PadCounter {
 public:
  explicit PadCounter(gpio_num_t pin) : pin_(pin) {}
  PadCounter(const PadCounter&) = delete;
  PadCounter& operator=(const PadCounter&) = delete;

  bool start() {
    pcnt_unit_config_t cfg = {};
    cfg.low_limit = -30000;
    cfg.high_limit = 30000;
    cfg.flags.accum_count = true;
    pcnt_chan_config_t pins = {};
    pins.edge_gpio_num = pin_;
    pins.level_gpio_num = -1;
    if (!check(pcnt_new_unit(&cfg, &unit_), "PCNT allocate") ||
        !check(pcnt_unit_add_watch_point(unit_, cfg.low_limit), "PCNT low") ||
        !check(pcnt_unit_add_watch_point(unit_, cfg.high_limit), "PCNT high") ||
        !check(pcnt_new_channel(unit_, &pins, &channel_), "PCNT attach") ||
        !check(gpio_set_pull_mode(pin_, GPIO_PULLDOWN_ONLY), "PCNT bias") ||
        !check(pcnt_channel_set_edge_action(channel_, PCNT_CHANNEL_EDGE_ACTION_INCREASE,
                                            PCNT_CHANNEL_EDGE_ACTION_HOLD), "PCNT edge") ||
        !check(pcnt_channel_set_level_action(channel_, PCNT_CHANNEL_LEVEL_ACTION_KEEP,
                                             PCNT_CHANNEL_LEVEL_ACTION_KEEP), "PCNT level") ||
        !check(pcnt_unit_enable(unit_), "PCNT enable")) return false;
    enabled_ = true;
    if (!check(pcnt_unit_clear_count(unit_), "PCNT clear") ||
        !check(pcnt_unit_start(unit_), "PCNT start")) return false;
    running_ = true;
    return true;
  }

  int stop() {
    if (!running_ || !check(pcnt_unit_stop(unit_), "PCNT stop")) return -1;
    running_ = false;
    int count = 0;
    return check(pcnt_unit_get_count(unit_, &count), "PCNT count") ? count : -1;
  }

  bool clear() {
    return running_ && check(pcnt_unit_clear_count(unit_), "PCNT clear");
  }

  ~PadCounter() {
    if (running_) check(pcnt_unit_stop(unit_), "PCNT cleanup stop");
    if (enabled_) check(pcnt_unit_disable(unit_), "PCNT disable");
    if (channel_) {
      check(pcnt_del_channel(channel_), "PCNT detach");
      check(gpio_set_pull_mode(pin_, GPIO_PULLDOWN_ONLY), "PCNT restore pull");
    }
    if (unit_) check(pcnt_del_unit(unit_), "PCNT release");
  }

 private:
  gpio_num_t pin_;
  pcnt_unit_handle_t unit_ = nullptr;
  pcnt_channel_handle_t channel_ = nullptr;
  bool enabled_ = false, running_ = false;
};

struct RawInput {
  uint32_t first[2]{}, changed[2]{};
  void take(const StereoBlock& block, int16_t* pcm, size_t offset) {
    for (unsigned k=0; k<2; ++k) {
      if (!offset) first[k] = block[k];
      for (unsigned j=k; j<2*kFrames; j+=2)
        changed[k] |= uint32_t(block[j]) ^ first[k];
    }
    for (size_t j=0; j<kFrames; ++j) pcm[offset+j] = block[2*j] >> 16;
  }
  void report(int edges) const {
    Serial.printf("MIC RAW gpio=38 rises=%d changed_L=%08lx changed_R=%08lx\n",
                  edges, changed[0], changed[1]);
  }
};

bool drainMic() {
  StereoBlock discard;
  for (size_t i = 0; i <= kDescriptors; ++i)
    if (!readBlock(discard)) return false;
  return true;
}

// A local diagnostic can capture the independent RX bus while the TX bus
// plays a fixed test signal. Never feed a recorded sample to this output.
bool output(const int16_t* pcm, int16_t* listen = nullptr) {
  if (!speaker) return false;
  if (listen && (!mic || pcm || !drainMic())) return false;
  RawInput raw;
  StereoBlock input;
  PadCounter sd(Pins::MIC_SD);
  const bool countMic = listen && sd.start();
  StereoBlock block = {};
  // Refresh the idle TX queue with silence before raising MAX98357A SD.
  for (size_t i = 0; i <= kDescriptors; ++i)
    if (!writeBlock(block) || (listen && !readBlock(input))) return false;
  PadCounter din(Pins::SPK_DOUT);
  const bool counting = din.start();
  const bool readSd = check(gpio_input_enable(Pins::SPK_SD), "SD readback");
  if (!check(gpio_set_level(Pins::SPK_SD, 1), "amplifier enable")) return false;
  delayMicroseconds(20);
  const int sdOn = readSd ? gpio_get_level(Pins::SPK_SD) : -1;
  const uint32_t baseline = rxOverflows;
  const bool validCount = countMic && sd.clear();
  if (listen) Serial.println("MIC START");
  int expected = 0;
  bool ok = true;
  for (size_t offset = 0; ok && offset < kSamples; offset += kFrames) {
    if (listen) {
      if (!readBlock(input)) { ok = false; break; }
      raw.take(input, listen, offset);
    }
    for (size_t j = 0; j < kFrames; ++j) {
      // The C5 gain strap is +12 dB. Apply -12 dB and bound decoder peaks.
      int32_t sample = pcm ? pcm[offset + j] / 4 : testSample(offset + j);
      if (sample > 5500) sample = 5500;
      if (sample < -5500) sample = -5500;
      // MSB first, with sixteen zero bits separating adjacent slots.
      // Each one-run creates one rising edge in each of two equal slots.
      const uint32_t bits = static_cast<uint16_t>(sample);
      expected += 2 * __builtin_popcount(bits & ~(bits >> 1));
      block[2 * j] = block[2 * j + 1] = sample * 65536;
    }
    ok = writeBlock(block);
  }
  if (listen) {
    raw.report(validCount ? sd.stop() : -1);
    if (rxOverflows != baseline) {
      Serial.println("SOUND ERROR local microphone overrun");
      ok = false;
    }
  }
  // A completed write only queues audio. Drain the entire ring before mute.
  memset(block, 0, sizeof(block));
  for (size_t i = 0; ok && i <= kDescriptors; ++i) ok = writeBlock(block);
  const bool muted = check(gpio_set_level(Pins::SPK_SD, 0), "amplifier mute");
  delayMicroseconds(20);
  const int sdOff = readSd ? gpio_get_level(Pins::SPK_SD) : -1;
  const int observed = counting ? din.stop() : -1;
  Serial.printf("DIN gpio=47 expected=%d observed=%d match=%d SD48 on=%d off=%d sd_ok=%d\n",
                expected, observed, int(ok && observed == expected), sdOn, sdOff,
                int(sdOn == 1 && sdOff == 0));
  return muted && ok;
}
}  // namespace

static bool isolated(uint32_t *changes, uint32_t rate) {
  if (!check(gpio_set_pull_mode(Pins::MIC_SD, GPIO_PULLDOWN_ONLY), "mic idle bias")) return false;
  delay(50 + 4096000u / rate);  // 2^18 SCK periods plus margin.
  StereoBlock samples;
  uint32_t baseline[2] = {};
  for (int n = -8; n < 8; ++n) {
    if (!readBlock(samples)) return false;
    if (n < 0) continue;
    for (unsigned ch = 0; ch < 2; ++ch) {
      if (!n) baseline[ch] = samples[ch];
      for (unsigned j = ch; j < 2*kFrames; j += 2)
        changes[ch] |= baseline[ch] ^ uint32_t(samples[j]);
    }
  }
  return true;
}

bool begin() {
  if (mic && speaker) return true;
  if (!check(gpio_set_level(Pins::SPK_SD, 0), "amplifier off") ||
      !check(gpio_set_direction(Pins::SPK_SD, GPIO_MODE_OUTPUT), "SD direction"))
    return false;
  clocksSafe = checkPads();
  if (!clocksSafe) return openChannel(false, speaker);
  if (!openChannel(true, mic, 16000) || !isolated(warmChanges, 16000)) return false;
  if (!check(i2s_channel_disable(mic), "standby")) return false;
  delay(100);
  const i2s_std_clk_config_t normal = I2S_STD_CLK_DEFAULT_CONFIG(kRate);
  if (!check(i2s_channel_reconfig_std_clock(mic, &normal), "8k clock") ||
      !check(i2s_channel_enable(mic), "restart") || !isolated(startupChanges, kRate)) return false;
  if (!openChannel(false, speaker)) {
    i2s_channel_disable(mic);
    i2s_del_channel(mic);
    mic = nullptr;
    return false;
  }
  return true;
}

void reportStartup() {
  Serial.printf("MIC CLOCKS allowed=%u cpu_mhz=%lu\n", unsigned(clocksSafe), getCpuFrequencyMhz());
  for (unsigned i=0; i<3; ++i)
    Serial.printf("MIC WEAK pin=%d up_cycles=%lu down_cycles=%lu high_mask=%u low_mask=%u\n",
      int(micPads[i]), probe[i].rise, probe[i].fall, probe[i].highMask, probe[i].lowMask);
  if (!mic) return;
  Serial.printf("MIC MATRIX gpio=%u enabled=%u invert=%u\n",
      unsigned(GPIO.func_in_sel_cfg[I2S0I_SD_IN_IDX].func_sel),
      unsigned(GPIO.func_in_sel_cfg[I2S0I_SD_IN_IDX].sig_in_sel),
      unsigned(GPIO.func_in_sel_cfg[I2S0I_SD_IN_IDX].sig_in_inv));
  Serial.printf("MIC ISOLATED16 samples=1280 changed_L=%08lx changed_R=%08lx\n",
                warmChanges[0], warmChanges[1]);
  Serial.printf("MIC ISOLATED samples=1280 changed_L=%08lx changed_R=%08lx\n",
                startupChanges[0], startupChanges[1]);
}

static constexpr char biasPattern[] = "010110100011101";
static constexpr unsigned interval = kSamples / (sizeof(biasPattern) - 1);
static_assert(interval == 10 * kFrames);

static bool readClip(int16_t* pcm, bool biasProbe) {
  if (!mic || !pcm) return false;
  StereoBlock block;
  RawInput raw;
  PadCounter sd(Pins::MIC_SD);
  // PCNT attachment briefly enables a pull-up. Discard those samples
  // and clear the counter before starting the measurement.
  const bool attached = sd.start();
  if (!drainMic()) return false;
  const bool counting = attached && sd.clear();
  const uint32_t baseline = rxOverflows;
  Serial.println("MIC START");
  for (size_t offset = 0; offset < kSamples; offset += kFrames) {
    if (biasProbe && offset % interval == 0) {
      const bool up = biasPattern[offset / interval] == '1';
      if (!check(gpio_set_pull_mode(Pins::MIC_SD, up ? GPIO_PULLUP_ONLY : GPIO_PULLDOWN_ONLY),
                 "bias test")) return false;
    }
    if (!readBlock(block)) return false;
    raw.take(block, pcm, offset);
  }
  const int edges = counting ? sd.stop() : -1;
  if (!biasProbe) raw.report(edges);
  else Serial.printf("BIAS CONTROL gpio=38 rises=%d pattern=%s\n", edges, biasPattern);
  if (rxOverflows != baseline) {
    Serial.println("SOUND ERROR microphone overrun");
    return false;
  }
  return true;
}

bool record(int16_t* pcm) { return readClip(pcm, false); }

// Slow DC voltmeter check. SD remains strictly an input. Stop the
// clocks so the mic can release the data line.
bool probeData() {
  if (!mic || !check(i2s_channel_disable(mic), "probe standby")) return false;
  delay(100);
  bool ok = true;
  for (auto bias : {GPIO_PULLDOWN_ONLY, GPIO_PULLUP_ONLY, GPIO_PULLDOWN_ONLY}) {
    if (!check(gpio_set_pull_mode(Pins::MIC_SD, bias), "SD weak bias")) {
      ok = false;
      break;
    }
    delay(50);
    Serial.printf("PROBE SD weak=%s gpio38=%d hold_ms=5000\n",
                  bias == GPIO_PULLUP_ONLY ? "UP" : "DOWN", gpio_get_level(Pins::MIC_SD));
    delay(5000);
  }
  const bool restored = check(gpio_set_pull_mode(Pins::MIC_SD, GPIO_PULLDOWN_ONLY), "SD restore");
  const bool restarted = check(i2s_channel_enable(mic), "probe restart");
  delay(560);
  return ok && restored && restarted && drainMic();
}
bool listenToTone(int16_t* pcm) { return pcm && output(nullptr, pcm); }
void makeTone(int16_t* pcm) {
  for (size_t i=0; i<kSamples; ++i) pcm[i] = 4 * testSample(i);
}

void biasTest(int16_t* scratch) {
  if (!mic) { Serial.println("BIAS FAIL clocks disabled"); return; }
  // A high-impedance input follows the weak bias. An active microphone
  // overrides it during its slot. Never drive the microphone's SD output.
  const bool ok = readClip(scratch, true);
  if (!check(gpio_set_pull_mode(Pins::MIC_SD, GPIO_PULLDOWN_ONLY), "bias restore") || !ok) {
    Serial.println("BIAS FAIL");
    return;
  }
  unsigned samples = 0, matches = 0, groups = 0;
  for (unsigned start = 0; start < kSamples; start += interval) {
    const int16_t expected = biasPattern[start / interval] == '1' ? -1 : 0;
    unsigned hits = 0;
    // The first blocks may still contain frames from the previous bias.
    for (unsigned i = start + 3*kFrames; i < start + interval; ++i) {
      if (scratch[i] == expected) ++hits;
      ++samples;
    }
    if (hits == interval - 3*kFrames) ++groups;
    matches += hits;
  }
  Serial.printf("BIAS samples=24000 compared=%u matches=%u groups=%u/15 follows_bias=%d\n",
                samples, matches, groups, matches == samples);
  memset(scratch, 0, kSamples * sizeof(*scratch));
  Serial.println("BIAS END");
}

bool play(const int16_t* pcm) { return pcm && output(pcm); }

// Sample the existing I2S pads independently of the DMA reader. Group clock
// samples by WS half and count the data highs on each BCLK rising edge.
static void padTrace(const char* bias) {
  constexpr uint32_t ck = 1u << Pins::MIC_BCLK, ws = 1u << Pins::MIC_WS;
  constexpr uint32_t sd = 1u << (Pins::MIC_SD - 32);
  unsigned edges[2] = {}, ones[2] = {}, total = 0, aligned = 0, bits = 0;
  uint32_t last = GPIO.in;
  bool phase = last & ws;
  // Sampling can be interrupted. Report only counts, never infer a framing
  // fault from one incomplete half-frame.
  const uint32_t start = micros();
  for (unsigned i = 0; i < 250000 && total < 256; ++i) {
    uint32_t now = GPIO.in;
    if ((now & ck) && !(last & ck)) {
      if (phase != bool(now & ws)) {
        if (total && bits == 32) ++aligned;
        phase = now & ws;
        bits = 0;
        ++total;
      }
      ++bits;
      ++edges[phase];
      if (GPIO.in1.val & sd) ++ones[phase];
    }
    last = now;
  }
  Serial.printf("RAW bias=%s us=%u halves=%u aligned32=%u low=%u/%u high=%u/%u\n",
    bias, unsigned(micros()-start), total, aligned, ones[0],edges[0],ones[1],edges[1]);
}

static void traceMic() {
  for (auto pin : {Pins::MIC_BCLK, Pins::MIC_WS, Pins::MIC_SD})
    if (!check(gpio_input_enable(pin), "pad input")) return;
  gpio_drive_cap_t normalBclk, normalWs;
  if (!check(gpio_get_drive_capability(Pins::MIC_BCLK, &normalBclk),"BCLK drive") ||
      !check(gpio_get_drive_capability(Pins::MIC_WS, &normalWs),"WS drive")) return;
  for (auto strength : {normalBclk, GPIO_DRIVE_CAP_1, GPIO_DRIVE_CAP_0}) {
    gpio_set_drive_capability(Pins::MIC_BCLK, strength);
    gpio_set_drive_capability(Pins::MIC_WS, strength);
    Serial.printf("RAW CLOCK DRIVE %d\n", int(strength));
    delay(560);
    gpio_set_pull_mode(Pins::MIC_SD, GPIO_PULLDOWN_ONLY);
    delay(1);
    padTrace("DOWN");
    gpio_set_pull_mode(Pins::MIC_SD, GPIO_PULLUP_ONLY);
    delay(1);
    padTrace("UP");
  }
  gpio_set_pull_mode(Pins::MIC_SD, GPIO_PULLDOWN_ONLY);
  gpio_set_drive_capability(Pins::MIC_BCLK, normalBclk);
  gpio_set_drive_capability(Pins::MIC_WS, normalWs);
}

static bool sweep() {
  reportStartup();
  for (auto pin : {Pins::MIC_BCLK, Pins::MIC_WS, Pins::MIC_SD}) {
    gpio_io_config_t config{};
    if (gpio_get_io_config(pin, &config) == ESP_OK)
      Serial.printf("ROUTE pin=%u input=%u output=%u mux=%u signal=%u\n",
        unsigned(pin), config.ie, config.oe, unsigned(config.fun_sel), unsigned(config.sig_out));
  }
  traceMic();
  for (auto pin : {Pins::MIC_BCLK, Pins::MIC_WS, Pins::MIC_SD, Pins::SPK_BCLK, Pins::SPK_WS}) {
    PadCounter counter(pin);
    if (!counter.start()) continue;
    const auto start = esp_timer_get_time();
    delay(20);
    const int count = counter.stop();
    const auto window = esp_timer_get_time() - start;
    if (count >= 0 && window > 0)
      Serial.printf("PAD gpio=%d rises=%d Hz=%.1f\n", int(pin), count, 1e6 * count / window);
  }
  struct Trial { unsigned rate; bool invert; };
  const Trial trials[] = {{8000,false}, {16000,false}, {32000,false}, {48000,false},
                          {16000,true}, {8000,false}};
  for (auto [rate, invert] : trials) {
    i2s_std_gpio_config_t pins = {
        .mclk = I2S_GPIO_UNUSED, .bclk = Pins::MIC_BCLK, .ws = Pins::MIC_WS,
        .dout = I2S_GPIO_UNUSED, .din = Pins::MIC_SD, .invert_flags = {}};
    pins.invert_flags.bclk_inv = invert;
    i2s_std_clk_config_t cfg = I2S_STD_CLK_DEFAULT_CONFIG(rate);
    if (!check(i2s_channel_disable(mic),"stop") ||
        !check(i2s_channel_reconfig_std_gpio(mic,&pins),"clock edge") ||
        !check(i2s_channel_reconfig_std_clock(mic,&cfg),"rate") ||
        !check(i2s_channel_enable(mic),"restart")) return false;
    delay(600);
    for (auto bias : {GPIO_PULLUP_ONLY, GPIO_PULLDOWN_ONLY}) {
      gpio_set_pull_mode(Pins::MIC_SD,bias);
      StereoBlock block;
      uint32_t both[2] = {}, changed[2] = {}, first[2] = {};
      for (int n = -8; n < 10; ++n) {
        if (!readBlock(block)) return false;
        if (n < 0) continue;
        for (unsigned ch = 0; ch < 2; ++ch) {
          if (n == 0) first[ch] = block[ch];
          for (unsigned j = ch; j < 2*kFrames; j += 2) {
            both[ch] |= block[j];
            changed[ch] |= uint32_t(block[j]) ^ first[ch];
          }
        }
      }
      Serial.printf("SLOTS rate=%u inverted=%u pull=%s L=%08lx/%08lx R=%08lx/%08lx\n", rate, invert,
        bias == GPIO_PULLUP_ONLY ? "UP" : "DOWN", both[0],changed[0],both[1],changed[1]);
    }
  }
  return true;
}

bool diagnose() {
  if (!mic) { reportStartup(); Serial.println("DIAG FAIL clocks disabled"); return false; }
  const bool ok = sweep();
  const bool restored = check(gpio_set_pull_mode(Pins::MIC_SD, GPIO_PULLDOWN_ONLY), "idle bias");
  Serial.println(ok && restored ? "DIAG END" : "DIAG FAIL");
  return ok && restored;
}
bool tone() { return output(nullptr); }

void stats(const int16_t* pcm) {
  if (!pcm) return;
  int32_t peak = 0;
  int64_t sum = 0, squares = 0;
  for (size_t i = 0; i < kSamples; ++i) {
    const int32_t value = pcm[i];
    const int32_t magnitude = value < 0 ? -value : value;
    if (magnitude > peak) peak = magnitude;
    sum += value;
    squares += value * value;
  }
  const double mean = static_cast<double>(sum) / kSamples;
  const double variance = static_cast<double>(squares) / kSamples - mean * mean;
  Serial.printf("PCM samples=24000 peak=%d mean=%.2f ac_rms=%.2f\n",
                static_cast<int>(peak), mean, sqrt(variance > 0 ? variance : 0));
}
}  // namespace Sound
