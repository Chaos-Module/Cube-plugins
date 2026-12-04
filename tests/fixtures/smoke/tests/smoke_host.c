#include <assert.h>
#include <string.h>
#include "cube_plugin.h"

static uint32_t rows, first_flags, opened, redraws;

static int32_t open_page(uint32_t owner, uint32_t page) {
    assert(owner == 7);
    opened = page;
    return 0;
}

static void redraw(uint32_t owner) {
    assert(owner == 7);
    redraws++;
}

static uint32_t row(uint32_t parent, const char *text, const char *subtitle,
                    uint32_t action, uint32_t flags) {
    (void)subtitle;
    (void)action;
    assert(parent == 9 && text && *text);
    if (rows == 0)
        first_flags = flags;
    return ++rows;
}

int main(void) {
    cube_host_v1 host = {sizeof(host), CUBE_ABI_V1, 7, open_page, redraw};
    const cube_ui_v1 ui = {sizeof(ui), CUBE_ABI_V1, 7, 9, row};
    assert(cube_plugin.size == sizeof(cube_plugin));
    assert(cube_plugin.magic == CUBE_DESCRIPTOR_MAGIC);
    assert(cube_plugin.abi == CUBE_ABI_V1);
    assert(strcmp(cube_plugin.id, "smoke") == 0 && cube_plugin.page_count == 2);
    assert(cube_plugin.title && cube_plugin.activate && cube_plugin.deactivate);
    assert(cube_plugin.render && cube_plugin.event);
    assert(cube_plugin.activate(NULL) != 0);
    host.abi++;
    assert(cube_plugin.activate(&host) != 0);
    host.abi = CUBE_ABI_V1;
    assert(cube_plugin.activate(&host) == 0);
    assert(strcmp(cube_plugin.title(0), "测试功能") == 0);
    assert(cube_plugin.render(0, &ui) == 0 && rows == 2);
    assert(first_flags == CUBE_ROW_SWITCH);
    assert(cube_plugin.event(0, 1) == 0 && redraws == 1);
    rows = 0;
    assert(cube_plugin.render(0, &ui) == 0 && rows == 2);
    assert(first_flags == (CUBE_ROW_SWITCH | CUBE_ROW_CHECKED));
    assert(cube_plugin.event(0, 2) == 0 && opened == 1);
    rows = 0;
    assert(cube_plugin.render(1, &ui) == 0 && rows == 1);
    assert(first_flags == CUBE_ROW_INFO);
    assert(cube_plugin.render(2, &ui) != 0);
    assert(cube_plugin.event(1, 1) != 0 && redraws == 1);
    assert(cube_plugin.deactivate() == 0);
    assert(cube_plugin.event(0, 1) != 0);
    assert(cube_plugin.render(0, &ui) != 0);
    assert(cube_plugin.activate(&host) == 0);
    rows = 0;
    assert(cube_plugin.render(0, &ui) == 0 && first_flags == CUBE_ROW_SWITCH);
    assert(cube_plugin.deactivate() == 0);
    return 0;
}
