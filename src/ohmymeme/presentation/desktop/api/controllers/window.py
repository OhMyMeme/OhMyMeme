class WindowController:
    """窗口动作的协议输入适配。"""

    def __init__(self, adapter, role, open_settings, close_settings, hide, minimize):
        # 原生能力和窗口生命周期由组合根注入。
        self._adapter = adapter
        self._role = role
        self._open_settings = open_settings
        self._close_settings = close_settings
        self._hide = hide
        self._minimize = minimize

    def open_settings(self):
        # 请求打开主窗口内的设置面板。
        return self._open_settings()

    def close_settings(self):
        # 关闭设置窗口。
        self._close_settings()

    def set_modal_open(self, opened):
        # 页面只报告弹层状态，不直接控制全局监听器。
        self._adapter.set_modal_open(opened)

    def minimize_window(self):
        # 请求系统最小化主窗口。
        return self._minimize()

    def hide_window(self):
        # 隐藏主窗口。
        self._hide()

    def move_window(self, dx, dy):
        # 窗口增量移动。
        self._adapter.move(self._role, dx, dy)

    def start_window_drag(self, button, root_x, root_y):
        # 原生拖动由平台适配器提供。
        return self._adapter.start_window_drag(self._role, button, root_x, root_y)

    def open_project_page(self):
        # 使用系统浏览器打开项目主页。
        return self._adapter.open_project_page()

    def resize_main_window(self, width, height):
        # 将绝对尺寸交给平台窗口接口。
        return self._adapter.resize_main_window(width, height)

    def start_window_resize(self, button, root_x, root_y):
        # 优先交给平台的原生缩放手势。
        return self._adapter.start_window_resize(button, root_x, root_y)

    def refresh_memes(self):
        # 通知主窗口刷新图集。
        self._adapter.evaluate_main("refreshMemes();")

    def refresh_tags(self):
        # 通知主窗口刷新标签。
        self._adapter.evaluate_main("refreshTags();")

    def refresh_collections(self):
        # 通知主窗口刷新分组。
        self._adapter.evaluate_main("refreshCollections();")
