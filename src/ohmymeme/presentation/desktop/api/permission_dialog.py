import json

_CAPABILITIES = {
    "library.read": ("读取图库", "查看图库信息并读取图片。", "image"),
    "library.write": ("写入图库", "导入图片或更新图库信息。", "image"),
    "ui.dialog": ("显示对话框", "打开文件、目录选择器或确认窗口。", "dialog"),
    "ui.notify": ("发送通知", "通过系统通知显示消息。", "bell"),
    "ui.clipboard.write": ("写入剪贴板", "替换剪贴板中的内容。", "clipboard"),
}


# 保留不足整分钟的秒数，不向下取整。
def _duration(seconds):
    for unit, suffix in ((3600, "小时"), (60, "分钟")):
        if seconds and seconds % unit == 0:
            return f"{seconds // unit} {suffix}"
    return f"{seconds} 秒"


# 逐项展示完整声明，未知字段也要出现在默认视图中。
def permission_rows(permissions):
    rows = []
    for group, values in permissions.items():
        if group in ("library", "ui"):
            for item in values:
                key = f"{group}.{item}"
                rows.append(_CAPABILITIES.get(key, ("其他权限", key, "alert")))
        elif group == "background":
            details = []
            for key, value in values.items():
                if key == "tasks":
                    details.append(f"最多同时运行 {value} 个任务")
                elif key == "runtime_seconds":
                    details.append(f"最长运行 {_duration(value)}")
                else:
                    details.append(f"{key} = {value}")
            if details:
                rows.append(("后台运行", "，".join(details), "clock"))
        elif group == "filesystem":
            for key, value in values.items():
                if key == "workspace":
                    if value:
                        rows.append(("使用工作区", "读写任务临时文件。", "folder"))
                elif key == "paths" and value:
                    rows.append(("访问指定路径", "、".join(value), "folder"))
                elif key != "paths":
                    rows.append(("其他文件权限", f"{key} = {value}", "alert"))
        elif group in ("events", "declared_endpoints"):
            if values:
                title = "订阅事件" if group == "events" else "声明的网络地址"
                rows.append((title, "、".join(values), "signal"))
        else:
            rows.append((group, json.dumps(values, ensure_ascii=False), "alert"))
    return rows


# 合并插件名称里的换行，独立展示包标识。
def identity(request):
    name = " ".join(request["name"].split())
    version = request["version"]
    return name, request["plugin_id"] + (f" · v{version}" if version else "")


# 非 Windows 平台沿用系统原生确认框，展示同一份权限说明。
def permission_message(request):
    name, package = identity(request)
    action = "升级" if request["upgrading"] else "安装"
    lines = [f"{action} {name}", package, ""]
    for title, detail, _ in permission_rows(request["permissions"]):
        lines.append(f"{title} · {detail}")
    if len(lines) == 3:
        lines.append("未声明额外权限")
    return "\n".join([*lines, "", "插件会以你的系统账户运行，请仅安装你信任的插件。"])


# 模板为宿主常量，所有外部文本都经 Text 属性赋值。
_WINDOW = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
 Title="插件权限确认" Width="440" SizeToContent="Height" WindowStyle="None"
 AllowsTransparency="True" Background="Transparent" ResizeMode="NoResize"
 WindowStartupLocation="CenterOwner" ShowInTaskbar="False"
 FontFamily="Microsoft YaHei UI" FontSize="13" Foreground="#EEEEEE"
 UseLayoutRounding="True" TextOptions.TextFormattingMode="Display">
 <Window.Resources>
  <Style TargetType="Button">
   <Setter Property="Foreground" Value="#EEEEEE"/>
   <Setter Property="Background" Value="#303030"/>
   <Setter Property="Height" Value="34"/>
   <Setter Property="Padding" Value="16,0"/>
   <Setter Property="Cursor" Value="Hand"/>
   <Setter Property="Template"><Setter.Value>
    <ControlTemplate TargetType="Button">
     <Border Name="Box" CornerRadius="6" BorderThickness="1"
      Background="{TemplateBinding Background}" Padding="{TemplateBinding Padding}">
      <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
     </Border>
     <ControlTemplate.Triggers>
      <Trigger Property="IsMouseOver" Value="True">
       <Setter TargetName="Box" Property="BorderBrush" Value="#888888"/>
      </Trigger>
      <Trigger Property="IsKeyboardFocused" Value="True">
       <Setter TargetName="Box" Property="BorderBrush" Value="#70B8FF"/>
      </Trigger>
      <Trigger Property="IsPressed" Value="True">
       <Setter TargetName="Box" Property="BorderBrush" Value="#EEEEEE"/>
      </Trigger>
     </ControlTemplate.Triggers>
    </ControlTemplate>
   </Setter.Value></Setter>
  </Style>
 </Window.Resources>
 <Border CornerRadius="12" Background="#191919" BorderBrush="#3A3A3A"
  BorderThickness="1" Padding="23,18,23,22">
  <DockPanel>
   <DockPanel DockPanel.Dock="Top" Margin="0,0,0,14">
    <Button DockPanel.Dock="Right" Content="×" FontSize="20" Width="32" Padding="0"
     AutomationProperties.Name="关闭" Background="Transparent" IsCancel="True"/>
    <Path Data="M10,1 L18,4 V10 Q18,16 10,20 Q2,16 2,10 V4 Z M6,10 L9,13 L14,8"
     Stroke="#70B8FF" StrokeThickness="1.6" VerticalAlignment="Center"
     Margin="0,0,10,0"/>
    <TextBlock FontSize="18" FontWeight="SemiBold" VerticalAlignment="Center"
     Text="插件权限确认"/>
   </DockPanel>
   <StackPanel DockPanel.Dock="Bottom" Orientation="Horizontal"
    HorizontalAlignment="Right" Margin="0,16,0,0">
    <Button Name="Cancel" Content="取消" IsCancel="True"
     Margin="0,0,10,0" MinWidth="72"/>
    <Button Name="Approve" Background="#0090FF" Foreground="#111111"/>
   </StackPanel>
   <ScrollViewer VerticalScrollBarVisibility="Auto"
    HorizontalScrollBarVisibility="Disabled">
    <StackPanel>
     <TextBlock Name="Plugin" FontSize="16" FontWeight="SemiBold" TextWrapping="Wrap"/>
     <TextBlock Name="Package" Foreground="#B4B4B4" Margin="0,3,0,16"
      TextWrapping="Wrap"/>
     <Border Background="#222222" CornerRadius="8" Padding="14,5">
      <StackPanel Name="Rows"/>
     </Border>
     <Button Name="Details" HorizontalAlignment="Left" Foreground="#B4B4B4"
      Margin="0,8,0,0" Padding="2,0" Background="Transparent"
      Content="›  查看原始权限声明"/>
     <TextBlock Name="Raw" Visibility="Collapsed" TextWrapping="Wrap"
      FontFamily="Consolas"
      Background="#111111" Padding="12" Foreground="#D4D4D4"/>
     <TextBlock Foreground="#B4B4B4" TextWrapping="Wrap" Margin="0,6,0,0"
      Text="插件会以你的系统账户运行，请仅安装你信任的插件。"/>
    </StackPanel>
   </ScrollViewer>
  </DockPanel>
 </Border>
</Window>"""

_ROW = """
<DockPanel xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
 Margin="0,10">
 <Path Name="Icon" Width="17" Height="17" Stretch="Uniform" Stroke="#B4B4B4"
  VerticalAlignment="Top" Margin="0,2,12,0" StrokeThickness="1.5"
  StrokeLineJoin="Round"/>
 <StackPanel>
  <TextBlock Name="Label" FontSize="14" FontWeight="SemiBold" TextWrapping="Wrap"/>
  <TextBlock Name="Detail" Foreground="#B4B4B4" TextWrapping="Wrap" Margin="0,3,0,0"/>
 </StackPanel>
</DockPanel>"""

_ICONS = {
    "image": "M2,2 H18 V18 H2 Z M2,15 L7,10 L10,13 L14,8 L18,12 M6,6 H8 V8 H6 Z",
    "clock": "M10,1 A9,9 0 1 1 9.99,1 Z M10,5 V10 L14,12",
    "dialog": "M1,2 H19 V18 H1 Z M1,7 H19 M4,4 H6",
    "clipboard": "M6,3 H2 V19 H18 V3 H14 M6,1 H14 V5 H6 Z M6,11 H14 M10,7 V15",
    "folder": "M1,3 H8 L11,6 H19 V18 H1 Z",
    "signal": "M7,6 Q2,10 7,14 M13,6 Q18,10 13,14 M4,3 Q-4,10 4,17 M16,3 Q24,10 16,17",
    "bell": "M2,16 Q4,14 4,9 A6,6 0 0 1 16,9 Q16,14 18,16 Z M8,19 H12",
    "alert": "M10,1 L19,18 H1 Z M10,7 V12 M10,14 V16",
}


# 在主窗口 STA 线程创建受其拥有的模态窗口，只有明确点击批准才返回成功。
def windows_permission_dialog(owner, request):
    import clr

    # .NET Framework 的 WPF 程序集需要完整名称才能从 GAC 解析。
    for assembly in ("WindowsBase", "PresentationCore", "PresentationFramework"):
        clr.AddReference(
            assembly
            + ", Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35"
        )
    clr.AddReference("System.Windows.Forms")
    from System import Action
    from System.Windows import Visibility
    from System.Windows.Forms import Screen
    from System.Windows.Interop import WindowInteropHelper
    from System.Windows.Markup import XamlReader
    from System.Windows.Media import Brushes, Geometry

    approved = False

    def show():
        # 仅从已验证的安装快照填充原生控件。
        nonlocal approved
        dialog = XamlReader.Parse(_WINDOW)
        WindowInteropHelper(dialog).Owner = owner.Handle
        area = Screen.FromHandle(owner.Handle).WorkingArea
        scale = owner._scale or 1.0
        dialog.MaxWidth = area.Width / scale - 16
        dialog.MaxHeight = min(620, area.Height / scale - 32)
        find = dialog.FindName
        find("Plugin").Text, find("Package").Text = identity(request)
        permissions = request["permissions"]
        rows = permission_rows(permissions) or [("未声明额外权限", "", "dialog")]
        for title, detail, icon in rows:
            row = XamlReader.Parse(_ROW)
            row.FindName("Label").Text = title
            row.FindName("Detail").Text = detail
            glyph = row.FindName("Icon")
            glyph.Data = Geometry.Parse(_ICONS[icon])
            if icon in ("alert", "clipboard", "folder"):
                glyph.Stroke = Brushes.Goldenrod
            find("Rows").Children.Add(row)
        raw = find("Raw")
        raw.Text = json.dumps(permissions, ensure_ascii=False, indent=2)
        details = find("Details")
        accept = find("Approve")
        accept.Content = "允许并升级" if request["upgrading"] else "允许并安装"

        def toggle(*_):
            # 展开原始字段时只滚动内容区。
            expand = raw.Visibility != Visibility.Visible
            raw.Visibility = Visibility.Visible if expand else Visibility.Collapsed
            details.Content = "⌄  收起原始权限声明" if expand else "›  查看原始权限声明"
            if expand:
                raw.BringIntoView()

        def approve(*_):
            # 关闭、取消和 Escape 均不进入此路径。
            dialog.DialogResult = True

        details.Click += toggle
        accept.Click += approve
        dialog.ContentRendered += lambda *_: find("Cancel").Focus()
        approved = dialog.ShowDialog() is True

    if owner.InvokeRequired:
        owner.Invoke(Action(show))
    else:
        show()
    return approved
