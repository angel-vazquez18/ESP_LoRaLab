#pragma once
#if defined(CONFIG_LORALAB_BOARD_HOMAR_C5) && CONFIG_LORALAB_BOARD_HOMAR_C5
#define PTT_PROFILE "ptt_capture_homar_c5_v2"
#define PTT_SCHEMA_SHA256 "c08836d72a3b90951e87194d89fb8c47ccc0d9f0a2780fb2f2f16b0b7754a380"
#define PTT_GPIO 39
#else
#define PTT_PROFILE "ptt_capture_v1"
#define PTT_SCHEMA_SHA256 "547a3d502ecd47b17bdb197fb35350bd7056b5ff73bbfc44d3e770acb3a87def"
#define PTT_GPIO 47
#endif
#define PTT_DEBOUNCE_US 50000LL
