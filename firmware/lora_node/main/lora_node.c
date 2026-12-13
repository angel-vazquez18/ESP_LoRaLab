#include "esp_err.h"

#include "control/node_control.h"
#include "platform/esp32_platform.h"
#include "transport/serial_transport.h"

void app_main(void)
{
    node_platform platform;
    esp32_platform_init(&platform);

    node_control *node = node_control_create(&platform);
    ESP_ERROR_CHECK(node ? ESP_OK : ESP_ERR_NO_MEM);

    ESP_ERROR_CHECK(esp32_platform_install_clock(node) ? ESP_OK : ESP_ERR_INVALID_STATE);
    serial_transport_run(node);
}
