# CCGuard

![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

> **本仓库来源**：本项目基于 [QingC2206/lib-fuxx-claude](https://github.com/QingC2206/lib-fuxx-claude) 修改，在原 macOS 实现之上新增 Windows 平台支持。
>
> 原始的 `net_check.py` 网络检查逻辑、macOS 端命令实现与安装方式由上游作者编写，遵循原仓库 [LICENSE](LICENSE)。上游地址：https://github.com/QingC2206/lib-fuxx-claude
>
> 本仓库新增内容：`ccguard_win.py`、`install_win.py`、三个 Windows `.bat` 入口，以及 `ccguard.py` 的平台分派分支。

**CCGuard 是启动 Claude 之前的一道安检闸门。** 它先把当前网络出口的五项证据摊开给你看，再由你决定要不要启动；退出后再帮你清理残留进程。

纯 Python 标准库，不需要 `pip install`。不安装 Claude、不读账号、不动聊天记录。

---

## 为什么需要它

Claude 的服务可用性和网络出口地域有关。而当出口不符合要求时，现象往往不是“打不开”，而是**能用一阵之后被限制**，很难归因到网络。

代理工具最常见的三个漏洞，恰好都不体现在“能不能上网”上：

| 漏洞 | 现象 | 原因 |
| --- | --- | --- |
| DNS 泄漏 | 网页正常，但解析在本地完成 | 系统 DNS 仍指向路由器或运营商，查询不进代理 |
| UDP 泄漏 | 浏览器可用，STUN 暴露真实 IP | 只开了系统代理（仅接管 TCP），UDP 走直连 |
| IPv6 泄漏 | IPv4 走代理，真实位置仍暴露 | 网卡持有公网 IPv6，且绕开代理直连 |

这三项都不会让你“上不了网”，所以平时发现不了。CCGuard 的做法是：启动前实测，把结果列出来。

实测样例（修复前 / 修复后）：

```
[3]  STUN / ICE 防漏   ❌ 报错   UDP 4/5 & TCP 3/3 (CN/US)     ← 1 个样本从真实出口漏出
[5]  DNS 解析器采样    ❌ 报错   检出 CN/HK DNS（10 个）        ← 解析全在国内
```

```
[3]  STUN / ICE 防漏   ✅ 正常   UDP 5/5 & TCP 3/3 (US)
[5]  DNS 解析器采样    ✅ 正常   1 个 DNS / US | 4/4 轮 | ECS 一致
```

---

## 快速开始（Windows）

**日常开关防泄漏，双击仓库里的 [`guard.bat`](guard.bat)**。输入 `1` 开启、`2` 关闭、`3` 查看状态。开启和关闭需按 `F10` 确认。开启前先连接 FlClash 并打开 TUN。详情见[一键开关](#一键开关)。

安装 Claude 启动前检查工具需要 **Windows 10/11 + Python 3.9 或以上**，安装无需管理员权限。

```bat
git clone https://github.com/linxiao0915/lib-fuxx-claude-win.git
cd lib-fuxx-claude-win
install.bat
```

默认安装到 `%LOCALAPPDATA%\ccguard`，生成 `bin\ccguard-*.cmd` 四个入口，并把 `bin` 加入当前用户 PATH。原有 PATH 条目和值类型（`REG_SZ` / `REG_EXPAND_SZ`）保持不变。

安装会先核对所有目标文件，遇到同名冲突时保留原文件。写入失败时会回滚本次已写入的程序、命令和安装记录。

安装后**新开一个命令提示符窗口**，PATH 才会生效。

### 四个命令

| 命令 | 行为 |
| --- | --- |
| `ccguard-check` | 只跑网络检查，输出结果并返回状态。不询问、不碰 Claude。 |
| `ccguard-cli [参数…]` | 检查后询问 `[y/N]`，输入 `y` 才启动 CLI。参数原样传给 Claude。 |
| `ccguard-desktop [参数…]` | 检查后询问 `[y/N]`，输入 `y` 才启动 Desktop。 |
| `ccguard-kill [--dry-run]` | 请求正常退出，清理残留进程，复核启动项。 |

即使检查出现报错或警告，仍由你看完结果决定；**回车默认不启动**。

### 一键启动脚本

`ccguard-start.bat` 把「检查 → 展示 → 确认 → 启动」串成一条命令：

```bat
ccguard-start.bat
ccguard-start.bat desktop
ccguard-start.bat strict
ccguard-start.bat desktop strict
```

| 参数 | 作用 |
| --- | --- |
| `desktop` | 启动 Claude Desktop，默认启动 Claude CLI |
| `strict` | 只有检查全部通过（返回码 0）才允许启动 |

`strict` 是 Windows 版新增选项，适合做成快捷方式固定使用。

### 指定 Python 解释器

安装器默认记录当前解释器。若它位于工具内置目录或临时目录，安装器会警告——这种路径在工具升级后会失效。建议显式指定：

```bat
set CCGUARD_PYTHON=C:\Python312\python.exe
install.bat
```

也可以传参：

```bat
install.bat --python "C:\Python312\python.exe" --prefix "%LOCALAPPDATA%\ccguard"
install.bat --no-path
```

`--no-path` 只复制文件，需手动把 `PREFIX\bin` 加入 PATH。

---

## 五项检查

| 检查项 | 检查范围 |
| --- | --- |
| 出口 IP 与属性 | 主出口 IP、地域与 ASN 属性标签（`ISP/商宽`、`云机房/IDC`、`WARP/代理`） |
| Claude 专属链路 | 实测 `claude.ai` 与 `api.anthropic.com` 边缘地域、`warp` 状态、与主出口的分流一致性 |
| STUN / ICE 防漏 | UDP STUN（含国内分流防漏样本与单次重传）、RFC 5389 TCP STUN |
| IPv6 路径检查 | 本机 IPv6 路由，以及默认/代理路径的 IPv6 出口 |
| DNS 解析器采样 | 通过 IPLeak 随机域名采样真实递归解析器，双源核验归属与 ECS 一致性 |

Claude 的两个端点都需要明确返回 `warp=off` 才确认 WARP 已关闭。IPv6 默认或代理路径超时、返回异常时会告警，即使本机 IPv6 路由不可用。

### 判定规则

地区规则以你选定的目标为基准，默认目标是 `US`。检查范围包含目标地区及其他已识别的地区。

| 情况 | 判定 |
| --- | --- |
| 目标地区（默认 US） | 正常 |
| CN / HK | 报错 |
| 其他地域、归属未知、WARP 开启、分流不一致 | 警告 |

单独检查可以用 `--expect-country JP` 指定目标。要让单独检查、CLI 和 Desktop 的启动前检查共用设置，在同一个命令行窗口配置 `CCGUARD_EXPECT_COUNTRY`。单独检查传入的 `--expect-country` 优先于环境变量。

```bat
set "CCGUARD_EXPECT_COUNTRY=JP"
ccguard-check
ccguard-start.bat strict
```

macOS 可用 `export CCGUARD_EXPECT_COUNTRY=JP`，再运行 `ccguard-check` 或 `ccguard-cli`。目标支持 `JP`、`SG` 等两位地区码。`CN` 和 `HK` 仍按报错规则处理。

### 返回码

| 状态 | 返回码 |
| --- | --- |
| 全部正常 | `0` |
| 至少一项报错 | `1` |
| 有警告但无报错 | `2` |
| 目标地区配置无效 | `64`（启动前检查会取消启动） |

`ccguard-kill` 另有独立返回码：`0` 未检出残留，`1` 仍有残留或操作失败，`2` 权限或归属未确认。

---

## Windows 与 macOS 的实现对照

四个命令语义一致，底层全部换成系统自带能力：

| macOS 依赖 | Windows 替换 |
| --- | --- |
| `codesign` 签名核验 | `Get-AuthenticodeSignature`，要求状态 Valid 且发布者为 Anthropic |
| `/Applications/Claude.app` | 固定候选目录 + 卸载注册表探测 |
| `launchctl` / `sfltool` | 用户启动项：`HKCU` Run 键与启动文件夹 |
| `osascript` 正常退出 | 按已核验的 PID 分别请求退出，随后逐个强制清理残留 |
| `libproc` / `ps` 归属核验 | CIM `Win32_Process` 核验可执行入口、当前用户 SID 和进程创建时间 |

### 行为差异

- Windows 没有 App 后台活动（BTM）模型。`ccguard-kill` 改为核验启动项，未发现时输出 `[OK] 开机启动项: 未发现 Claude 启动项`。
- 桌面版依赖 Authenticode 签名。未签名或发布者不是 Anthropic 时拒绝启动。
- 进程清理只处理当前用户身份已核验的 Claude 进程及其关联进程。归属无法确认时跳过并报告。
- CLI 通过已知原生安装路径、PATH 中的入口或全局 npm 安装入口识别。临时 `npx` 或其他安装路径可能无法识别。
- 不执行提权，不写系统目录，全部文件位于用户目录。

---

## 配置参考

```bat
ccguard-check
ccguard-check --expect-country SG
ccguard-check --json
ccguard-check --timeout 7 --retries 2 --dns-samples 4
ccguard-check --warn-datacenter
ccguard-check --proxy http://127.0.0.1:7890
ccguard-check --help
```

| 参数 | 作用 |
| --- | --- |
| `--expect-country` | 设置本次检查的目标地区，优先于 `CCGUARD_EXPECT_COUNTRY`，默认 `US` |
| `--timeout` | 单次网络操作基础超时（默认 7.0 秒，Claude 链路与跨洋 DNS 自动放宽到 8.5~9.0 秒） |
| `--retries` | 冷启动握手超时与瞬态抖动的指数退避重试次数（默认 2） |
| `--dns-samples` | DNS 采样轮次（1~20） |
| `--proxy` | 走指定 HTTP/HTTPS 代理 |
| `--warn-datacenter` | 云机房/IDC ASN 告警 |
| `--json` | 输出结构化报告，`schema_version=4`，`expected_country` 记录本次目标地区 |

导出 JSON 时建议设置编码，否则 Windows 可能写成 GBK：

```bat
set PYTHONIOENCODING=utf-8
ccguard-check --json > report.json
```

---

## 常见配置问题

以 FlClash（mihomo 内核）为例，实测过的三类泄漏及其修法。

### 1. DNS 泄漏：只在 profile 里配了 DNS 还不够

profile 加了境外 DoH，但网卡 DNS 仍指向路由器时，发往路由器的查询命中**本地子网直连路由**，优先级高于 TUN 默认路由，根本不进内核——`dns-hijack` 拦不到。

```powershell
# 先取值确认 TUN 的 DNS 地址
Get-DnsClientServerAddress -AddressFamily IPv4

# 把物理网卡 DNS 指向内核（示例地址，以实际输出为准）
Set-DnsClientServerAddress -InterfaceAlias 'WLAN' -ServerAddresses 198.18.0.2
ipconfig /flushdns
```

⚠️ 改完后 FlClash 不运行就没有 DNS，上不了网。恢复必须交回 DHCP：

```powershell
Set-DnsClientServerAddress -InterfaceAlias 'WLAN' -ResetServerAddresses
ipconfig /flushdns
```

**不要写成“改回原网关地址”**。写死的地址在换网络后必然失效：实测换网段后网关从 `192.168.0.1` 变成 `192.168.3.1`，旧地址属于一个已不存在的网段，所有域名解析超时，表现为“网页打不开但 IP 直连正常”。

也可以直接用 `flclash-start.bat` 包装脚本，它会自动切换并在 FlClash 退出后恢复。

### 2. STUN 泄漏：国内 STUN 域名命中了直连规则

`stun.miwifi.com` 通常落在 `GEOIP,CN,DIRECT` 上。要消除这一项，需在它**之前**显式加规则：

```yaml
rules:
  - DOMAIN,stun.miwifi.com,节点选择
  - GEOIP,CN,DIRECT      # 必须在这条之后
  - MATCH,节点选择
```

### 3. IPv6 泄漏：网卡持有公网 IPv6 且绕代理

如果本机 IPv6 实际不通，禁用绑定比保留更好——既是泄漏面，也会让检查项只能记警告：

```powershell
Disable-NetAdapterBinding -Name 'WLAN' -ComponentID ms_tcpip6
```

恢复：`Enable-NetAdapterBinding -Name 'WLAN' -ComponentID ms_tcpip6`

### profile 的 DNS 段参考

```yaml
dns:
  enable: true
  ipv6: false
  respect-rules: true          # 关键：DNS 查询按 rules 分流
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  default-nameserver:          # 仅用于解析 DoH 域名，须国内可达
    - 223.5.5.5
    - 119.29.29.29
  proxy-server-nameserver:     # 解析代理节点域名，不能省，否则死循环
    - https://doh.pub/dns-query
  nameserver:
    - https://1.1.1.1/dns-query
    - https://dns.google/dns-query
```

---

## 什么时候需要开启

三块功能可以分开用，不必全开。先看你要做什么：

| 功能 | 该开的场景 | 不必开的场景 |
| --- | --- | --- |
| `ccguard-check` 等四个命令 | 要用 Claude CLI / Desktop，想先确认出口地域和泄漏面 | 不用 Claude，只是浏览网页 |
| DNS 接管 + 禁用 IPv6 | 长期挂 FlClash 的 TUN，需要堵住 DNS、UDP、IPv6 三条泄漏路径 | 日常上网；FlClash 偶尔开；经常换 WiFi 或插网线 |
| DNS 自愈守护 | 已接管 DNS，担心脚本被强杀、断电后把自己关在断网状态 | 没接管 DNS，或长期关着 FlClash |

双击 `guard.bat`，输入 `3` 查看 TUN、网卡 DNS、IPv6 和守护状态。看完可在同一个菜单输入 `1`，再按 `F10` 开启。

**不建议长期开着的两种情况**：

- FlClash 十天半月才开一次。接管期间 FlClash 一停就断网，靠自愈守护兜底也只是缩短断网时间，不如不开。
- 经常换网络。换 WiFi 或插网线后 DHCP 会重新下发，可在菜单重新开启以覆盖新网卡。

需要长期稳定挂代理、且机器位置固定时，开着最省心。

---

## 一键开关

双击 [`guard.bat`](guard.bat)，输入数字并按回车。

| 按键 | 操作 |
| --- | --- |
| `1` | 选择开启，按 `F10` 确认或 `Esc` 取消 |
| `2` | 选择关闭，按 `F10` 确认或 `Esc` 取消 |
| `3` | 查看状态 |
| `0` | 退出菜单 |

菜单忽略空行和无效文本。开启和关闭在键盘确认后才按需弹出 Windows 管理员授权。查看状态无需管理员。`guard.bat` 与 `ccguard_guard.ps1` 放在同一个目录即可使用。

开启防护时执行以下步骤。

1. 检查 TUN 是否就绪。没连上直接拒绝，**不改任何配置**，返回码 `3`
2. 按网卡 GUID 将首次启用前的 DNS 和 IPv6 状态写入 `%LOCALAPPDATA%\ccguard\guard-state.json`。重复启用只补录尚未备份的网卡
3. 网卡 DNS 指向 TUN 的内核地址，禁用这些网卡的 IPv6 协议绑定
4. 验证域名解析，再检查自愈守护任务。启用失败时回滚本次改动，保留此前启用的防护

关闭防护时按备份恢复网卡的 DNS 和 IPv6 状态，再移除守护任务和启动器。恢复失败时保留备份供重试。菜单选择关闭时，如果没有备份，会提示并保持网卡设置。

自动化可从管理员终端调用 `guard.bat -On` 或 `guard.bat -Off`，也可用 `guard.bat -Status` 只读查询。显式使用 `-Off` 且没有备份时，会按「交回 DHCP + 启用 IPv6」恢复。旧版 `guard-on.bat`、`guard-off.bat` 和 `guard-status.bat` 仍可供已有快捷方式调用。

直接调用的返回码如下。

| 码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 缺少 `ccguard_guard.ps1` |
| 2 | 没找到可处理的物理网卡 |
| 3 | TUN 未就绪，未做任何修改 |
| 4 | 非管理员权限 |
| 5 | 启用失败，本次改动已回滚 |
| 6 | 防护操作未完成，查看具体错误后重试 |

开启只处理当时检测到的物理网卡。更换网络后可重新开启，给新网卡补上备份和防护。关闭防护时如果备份里的网卡暂未接入，重新接入后可重试恢复。

`ccguard_guard.ps1` 和 `flclash_dns_guard.ps1` 操作同一组网卡设置，**不要同时用**。前者管「手动长期开关」，后者管「随 FlClash 启停自动切换」。

---

## 自动切换 DNS（包装脚本）

手工改网卡的代价不在命令难记，而在它把长期状态交给人保管。FlClash 一停、一换网，就得记着改回来，忘了就是全站解析失败。

`flclash-start.bat` 把这个长期状态改成临时闭环。

```bat
flclash-start.bat             :: 启动 FlClash，TUN 就绪后切 DNS，退出时自动恢复
flclash-start.bat -DryRun     :: 只打印计划，不改配置、不启动程序
flclash-start.bat -Recover    :: 脚本被强杀后，用它还原 DNS
```

需要右键「以管理员身份运行」，修改网卡 DNS 必须有管理员权限。

流程：

1. 把物理网卡当前 DNS 状态写入 `%LOCALAPPDATA%\ccguard\dns-state.json`，含 `EnableDHCP` 标记
2. 启动 FlClash。已在运行则跳过启动，直接接管
3. 轮询等待 TUN 网卡出现，读取它的 DNS 地址；网卡已出现但没下发 DNS 时，按 fake-ip 网段推断 `.2`
4. 把物理网卡 DNS 指向该地址，立即验证解析。失败就地回滚，不会停在断网状态
5. 等待结束，判据有两个：FlClash 进程退出，或 TUN 网卡消失超过 `-TunGoneSeconds`（默认 10 秒）
6. 恢复 DNS：原本是 DHCP 走 `-ResetServerAddresses`，原本是静态地址则写回原值

关键在最后一步。脚本恢复的是**原始状态**，不是某个写死的地址，所以换网络后依然正确。

第 5 步的双判据不是多余的。FlClash 关闭窗口只会缩到托盘，进程还在，但 TUN 已经拆掉——此时 DNS 指着不存在的内核地址，等于断网。只看进程是否退出会一直卡在这个状态。

实测：TUN 网卡变为不可用、FlClash 进程仍在的情况下，脚本在 10 秒后输出 `[提示] TUN 网卡已消失 10s，判定代理已关闭，恢复 DNS。`，DNS 从 `198.18.0.2` 交回 DHCP，状态文件删除，解析与网页访问随即恢复。

参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `-InterfaceAlias` | 自动 | 物理网卡名。留空则取带默认路由的非虚拟网卡 |
| `-FlClashExe` | 自动 | FlClash 路径。留空则按常见安装位置或运行中进程推断 |
| `-WaitSeconds` | 90 | 等 TUN 就绪的最长秒数 |
| `-TunGoneSeconds` | 10 | TUN 消失持续多久判定代理已关闭 |
| `-DryRun` | 关 | 只打印计划，不动配置 |
| `-Recover` | 关 | 只恢复 DNS，不启动程序 |
| `-KeepDns` | 关 | 退出后保留内核 DNS，仅调试用，会导致断网 |

返回码：

| 码 | 含义 |
| --- | --- |
| 0 | 正常结束 |
| 2 | 参数或环境错误（网卡名、FlClash 路径不存在） |
| 3 | 规定时间内 TUN 未就绪，DNS 未修改 |
| 4 | 非管理员权限 |
| 5 | 切换后解析失败，已自动回滚 |

注意事项：

- 脚本被任务管理器强杀时，`finally` 不会执行。用 `-Recover` 补救。
- FlClash 冷启动后可能停在未连接状态。需在界面点一下开启，脚本会继续等 TUN，直到超时。
- 脚本只处理 DNS。IPv6 绑定仍需按上一节手动禁用或恢复。
- 从托盘退出 FlClash 后，若想恢复防泄漏状态，需要重跑脚本。

---

## 不开代理也不断网：DNS 自愈守护

包装脚本降低了风险，但没有消除。以下情况仍可能让网卡 DNS 停在 `198.18.x`，而 TUN 已经不在：

- 脚本被任务管理器强杀
- 断电、蓝屏、进程崩溃
- 手工按文中的命令改过 DNS，之后忘了恢复

这些情况下解析全部超时，表现为「IP 能通、网页打不开」。`ccguard_dns_selfheal.ps1` 专门处理这一种故障。

**判定条件**：网卡 DNS 落在 `198.18.0.0/16`（fake-ip 段，只由 TUN 提供），且当前不存在 TUN 网卡。两个条件同时满足才动手，避免误伤正常状态。

**动作**：`Set-DnsClientServerAddress -ResetServerAddresses`，交回 DHCP 自动获取。

**部署**：注册为计划任务 `CCGuard DNS Self-Heal`，登录时触发一次，之后每 5 分钟巡检一次。需要管理员权限。

```bat
selfheal-setup.bat      :: 部署守护
selfheal-remove.bat     :: 移除守护
```

脚本会复制到 `%LOCALAPPDATA%\ccguard\lib\ccguard\`，再注册任务。重复执行幂等。

任务不直接调用 `powershell.exe`，而是调用同目录的 `ccguard_dns_selfheal.vbs`。原因：`-WindowStyle Hidden` 是 PowerShell 在进程创建后才隐藏自身窗口，任务每次触发仍会闪一个控制台窗口；每 5 分钟一次相当扰人。VBS 以隐藏方式拉起子进程，从一开始就没有可见窗口，同时把退出码传回任务。

手工操作：

```powershell
$s = "$env:LOCALAPPDATA\ccguard\lib\ccguard\ccguard_dns_selfheal.ps1"

& $s -CheckOnly -Verbose      # 只读检查
& $s -Verbose                 # 运行一次并显示详情
& $s                          # 静默运行（计划任务用）
& $s -Install                 # 部署
& $s -Uninstall               # 移除

Get-Content "$env:LOCALAPPDATA\ccguard\dns-selfheal.log" -Tail 20
```

返回码：`0` 正常或已修复，`1` 发现异常但修复失败，`4` 非管理员权限。

守护只在异常时写日志，正常巡检不留痕迹。日志文件保留最近 200 行。

实测：把 DNS 手工设为 `198.18.0.2` 制造故障，触发计划任务后 8 秒内恢复为 `192.168.3.1`，解析立即正常，任务返回码 `0x0`。卸载与重新部署同样验证过。

两个实现细节值得记一笔：部分环境把 `schtasks.exe` 列入程序黑名单，只能走 `Register-ScheduledTask`；`-RepetitionDuration ([TimeSpan]::MaxValue)` 会生成超范围的 `P99999999DT23H59M59S` 并报 `0x80041318`，所以任务用 XML 定义、重复间隔只给 `Interval`。

---

## macOS 用法

需要 **macOS + Python 3.9 或以上**。普通用户安装，不需要 `sudo`。

```sh
git clone https://github.com/linxiao0915/lib-fuxx-claude-win.git
cd lib-fuxx-claude-win
bash install.sh
export PATH="$HOME/.local/bin:$PATH"
rehash
```

安装结构：

```text
~/.local/bin/ccguard-check     ─┐
~/.local/bin/ccguard-cli        │
~/.local/bin/ccguard-desktop    ├─> ~/.local/lib/ccguard/ccguard.py
~/.local/bin/ccguard-kill      ─┘                       └─> net_check.py
~/.local/lib/ccguard/manifest.json    文件校验和、Python 路径及 PATH 记录
```

Desktop 固定启动 `/Applications/Claude.app`，启动前核验应用包标识、主程序路径与 Anthropic Developer ID 签名（Team ID `Q6L2SF6YDW`）。路径不存在、身份不匹配或签名失败都会停止启动，不会转而搜索同名应用。

macOS 版还支持 App 后台活动（BTM）状态检查，需一次性授权：

```sh
bash ~/.local/lib/ccguard/background-access.sh enable
```

该脚本仅授予当前用户免密执行 `/usr/bin/sfltool dumpbtm` 的权限，写入权限 `0440` 的 sudoers 文件，不授权其他命令。撤销：

```sh
bash ~/.local/lib/ccguard/background-access.sh disable
```

从旧命令迁移（`fuck-claude-*` / `kill-claude`）在已经有旧包时直接跑 `bash install.sh` 即可，安装器会校验、备份后替换。

---

## 项目结构

```text
ccguard.py          命令流程与平台分派
net_check.py        五项网络诊断（跨平台）
ccguard_win.py      Windows 端 check/cli/desktop/kill 实现
install.py          macOS 安装/迁移/卸载
install_win.py      Windows 安装/卸载与 PATH 登记
build_release.py    macOS 分发包构建
background-access.sh  macOS 后台状态只读授权
flclash-start.bat   DNS 切换包装脚本入口（Windows，需管理员）
flclash_dns_guard.ps1  DNS 切换与恢复逻辑
ccguard_dns_selfheal.ps1  DNS 自愈守护（巡检 + 部署/卸载）
selfheal-setup.bat  部署自愈守护（Windows，需管理员）
selfheal-remove.bat 移除自愈守护
guard.bat           Windows 防泄漏菜单，开启、关闭、查看状态
ccguard_guard.ps1   防泄漏逻辑（DNS 接管、IPv6 与守护）
guard-on/off/status.bat  兼容旧快捷方式
tests/              单元测试
docs/               附加说明（出口防泄漏配置）
```

---

## 已知限制

**检查的边界**

- 结果只代表当次采样，不保证浏览器、其他应用或后续网络状态一致。
- **不代表 Claude 服务端一定接受该出口。** 本工具只验证本机出口与泄漏面。
- 不采集浏览器 ICE，不检测独立安全 DNS。DoH 查询仅作辅助诊断。
- DNS 采样不使用 HTTP 代理，仍受系统解析和 TUN 路由影响。
- 检查会访问第三方 IP、DNS 和 STUN 服务。

**Windows 版的验证状态**

以下路径在开发环境没有可测样本，**未经实机验证**：

- 真实启动 Claude Desktop（本机未安装，签名核验无样本）
- 真实 `taskkill` 清理（无运行中的 Claude 进程）
- 受限用户与管理员权限场景
- 发布者名称 `Anthropic` 的实际匹配结果

已验证部分：`ccguard-check` 五项输出与返回码、`kill --dry-run` 只读预览、安装/重装/卸载幂等与本地修改保护、参数错误返回 `2`、Claude 未安装返回 `127`、`ccguard-start.bat` 全流程。

**平台支持**

macOS 与 Windows。Linux 未适配。

---

## 更新与卸载

**Windows**

```bat
git pull --ff-only
install.bat
uninstall.bat
```

或在源码已删除时：

```bat
python -B "%LOCALAPPDATA%\ccguard\lib\ccguard\install_win.py" --uninstall
```

卸载只移除未被修改的文件和本工具实际追加的 PATH 条目。手动添加的条目、归属无法确认的旧条目和本地修改会保留。使用 `--no-path` 重装时，已有的 PATH 归属记录会保留。

**macOS**

```sh
git pull --ff-only
bash install.sh
bash uninstall.sh
```

再次安装不会重复添加 PATH，也不会覆盖未登记的同名文件或安装后手动修改的文件。

---

## 开发与测试

Windows

```bat
python -X utf8 -B -m unittest discover -s tests -p test_net_check.py -q
python -X utf8 -B -m unittest discover -s tests -p "test_windows*.py" -q
```

macOS

```sh
python -X utf8 -B -m unittest discover -s tests -q
```

测试替换网络访问、进程列表、启动/退出调用和信号；安装与迁移测试只操作临时目录。测试不会实际执行四个入口命令，也不会启动或关闭 Claude。

---

## 致谢与许可

原始实现与网络检查逻辑来自 [QingC2206/lib-fuxx-claude](https://github.com/QingC2206/lib-fuxx-claude)，本仓库在此基础上增加 Windows 支持与配置文档。

许可证：[MIT](LICENSE)
