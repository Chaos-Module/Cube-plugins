#include "cube_plugin.h"

static const cube_host_v1 *host;
static uint32_t enabled;

static int32_t activate(const cube_host_v1 *api) {
    if (!api || api->size != sizeof(*api) || api->abi != CUBE_ABI_V1)
        return -1;
    host = api;
    enabled = 0;
    return 0;
}

static int32_t deactivate(void) {
    host = NULL;
    return 0;
}

static const char *title(uint32_t page) {
    return page == 0 ? "测试功能" : "设置";
}

static int32_t render(uint32_t page, const cube_ui_v1 *ui) {
    if (!host || !ui || page > 1)
        return -1;
    if (page == 0) {
        ui->row(ui->parent, "开关", NULL, 1,
                CUBE_ROW_SWITCH | (enabled ? CUBE_ROW_CHECKED : 0));
        ui->row(ui->parent, "设置", NULL, 2, CUBE_ROW_LINK);
    } else {
        ui->row(ui->parent, "说明", "仅用于测试", 0, CUBE_ROW_INFO);
    }
    return 0;
}

static int32_t event(uint32_t page, uint32_t action) {
    if (!host || page != 0)
        return -1;
    if (action == 2)
        return host->open_page(host->owner, 1);
    if (action != 1)
        return -1;
    enabled = !enabled;
    host->redraw(host->owner);
    return 0;
}

const cube_plugin_v1 cube_plugin = {
    sizeof(cube_plugin_v1), CUBE_DESCRIPTOR_MAGIC, CUBE_ABI_V1,
    "smoke", 2, activate, deactivate, title, render, event,
};
