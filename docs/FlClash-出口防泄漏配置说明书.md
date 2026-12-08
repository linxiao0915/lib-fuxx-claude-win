# FlClash + CCGuard 出口防泄漏配置说明书

**文档版本**：1.0
**编写日期**：2026-12-08
**适用环境**：Windows 10/11 + FlClash（mihomo 内核）+ CCGuard `net_check.py`
**验证基线**：`ccguard-check` 返回码 0，5 项全正常
**覆盖范围**：仅记录实际修改并验证成功的四处改动。未实施项不在本文档内。

---

## 目录

1. [修改点总览](#一修改点总览)
2. [M1：FlClash 启用境外 DNS](#m1flclash-启用境外-dns)
3. [M2：STUN 探测目标强制走代理](#m2stun-探测目标强制走代理)
4. [M3：网卡 DNS 指向 TUN 内核](#m3网卡-dns-指向-tun-内核)
5. [M4：禁用 WLAN 的 IPv6](#m4禁用-wlan-的-ipv6)
6. [整体验证](#二整体验证)
7. [回滚](#三回滚)
8. [完整配置文件](#四完整配置文件)
9. [自动化：DNS 切换包装脚本](#五自动化dns-切换包装脚本)
10. [DNS 自愈守护](#六dns-自愈守护)
11. [一键开关](#七一键开关)
12. [注意事项](#八注意事项)

---

## 一、修改点总览

| # | 修改位置 | 原始问题 |
|---|---|---|
| M1 | FlClash profile 的 `dns` 段 | 无 `dns` 段，使用默认国内 DoH（doh.pub / alidns），DNS 全部 CN |
| M2 | FlClash profile 的 `rules` | `stun.miwifi.com` 命中 `GEOIP,CN,DIRECT`，UDP 从真实出口发出 |
| M3 | WLAN 网卡 DNS | 指向路由器 `192.168.0.1`，本地子网路由绕过 TUN，DNS 交给电信 |
| M4 | WLAN 网卡 IPv6 绑定 | 持有电信公网 IPv6 `2001:db8:0:1:...` 且绕代理直连，既是泄漏面又触发警告 |

**改动前后对比**：

| 检测项 | 改动前 | 改动后 |
|---|---|---|
| 出口 IP | `198.51.100.10` US | 不变 |
| Claude 链路 | US/ORD 一致 | 不变 |
| STUN 防漏 | `UDP 4/5 & TCP 3/3 (CN/US)` 报错 | `UDP 5/5 & TCP 3/3 (US)` 正常 |
| IPv6 路径 | 警告，本机未确认 | 正常，本机无路由 |
| DNS 解析器 | 10 个 CN（Chinanet） | 1~3 个 US/Anycast |
| 结论 | 报错，返回码 1 | 正常，返回码 0 |

---

## M1：FlClash 启用境外 DNS

### 位置

`%APPDATA%\com.follow\clash\profiles\378453338288558080.yaml`，文件开头（现第 1–14 行）。

完整路径：`%APPDATA%\com.follow\clash\profiles\378453338288558080.yaml`

### 原始问题

profile 里没有 `dns` 段，FlClash 走内置默认，`nameserver` 是 `doh.pub` + `alidns.com`，两家都在国内。解析全程在国内完成，实测采样到 **10 个** Chinanet 解析器（如 `113.96.17.165`、`113.96.17.196`）。

### 具体改动

在 `proxies:` 之前插入：

```yaml
dns:
  enable: true
  ipv6: false
  respect-rules: true
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  default-nameserver:
    - 223.5.5.5
    - 119.29.29.29
  proxy-server-nameserver:
    - https://doh.pub/dns-query
  nameserver:
    - https://1.1.1.1/dns-query
    - https://dns.google/dns-query
```

### 执行步骤

1. 备份配置文件：
   ```bat
   cp 378453338288558080.yaml 378453338288558080.yaml.bak
   ```
2. 插入上述 `dns` 段
3. FlClash「配置」页点一下当前配置卡片重载，或退出 FlClash 再启动

### 验证方法

运行 `ccguard-check`，看第 5 项 DNS 解析器采样，CN 数量应从 10 降到个位数以下。

### 注意事项

`proxy-server-nameserver` 必须保留一个国内可用的 DoH。省掉会导致解析代理节点域名时死循环，直接断网。

---

## M2：STUN 探测目标强制走代理

### 位置

同上文件，`rules` 段（现第 38–43 行）。

### 原始问题

`stun.miwifi.com` 解析出国内 IP，命中 `GEOIP,CN,DIRECT` 走直连。STUN 采样因此拿到真实出口 `198.51.100.22`（CN），该项报错。实测改前为 `UDP 4/5 & TCP 3/3 (CN/US)`。

### 具体改动

在 `GEOIP,CN,DIRECT` **之前**插入一行：

```yaml
  - DOMAIN,stun.miwifi.com,节点选择
```

改后 `rules` 段：

```yaml
rules:
  - DOMAIN-SUFFIX,google.com,节点选择
  - DOMAIN-SUFFIX,github.com,节点选择
  - DOMAIN,stun.miwifi.com,节点选择
  - GEOIP,CN,DIRECT
  - MATCH,节点选择
```

### 执行步骤

1. 在 `GEOIP,CN,DIRECT` 上方插入该行
2. FlClash 重载配置

### 验证方法

第 3 项应变为 `UDP 5/5 & TCP 3/3 (US)`。

实测 M1 + M2 完成后：STUN 由报错转正常，DNS 由 10 个 CN 降到 3 个 CN。

### 注意事项

顺序不能反。`GEOIP,CN` 排在上面会先匹配走直连，这条规则就失效。

---

## M3：网卡 DNS 指向 TUN 内核

### 位置

WLAN 网卡 IPv4 DNS（系统设置，不是配置文件）。

### 原始问题

WLAN DNS 为 `192.168.0.1`（路由器）。发往路由器的包命中本地子网直连路由，**优先级高于 TUN 默认路由，不进 TUN**，`dns-hijack: any:53` 拦不到，路由器再转发给电信 `219.128.128.x`。

这是 M1 改完后仍残留 3 个 CN 的原因：TUN 已劫持，但这条路径根本没过 TUN。

### 具体改动

```powershell
Set-DnsClientServerAddress -InterfaceAlias 'WLAN' -ServerAddresses 198.18.0.2
ipconfig /flushdns
```

`198.18.0.2` 是 FlClash TUN 网卡自动分配的 DNS 地址，用下面命令可查证：

```powershell
Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object {$_.ServerAddresses.Count -gt 0}
```

输出中 `FlClash => 198.18.0.2`。

### 执行步骤

1. 先确认网卡是 DHCP 还是静态。用 `Get-DnsClientServerAddress` 只能看到当前地址，看不出来源；要判断来源查注册表 `EnableDHCP`（`1` 为自动获取）
2. 执行上面两条命令
3. 立刻验证解析与外网连通，确认没断网
4. 若网卡原本是静态 DNS，恢复时不能用 `-ResetServerAddresses`，要写回原地址

### 验证方法

第 5 项应变为 `1 个 DNS / US | 4/4 轮 | ECS 一致`。

辅助验证：

```powershell
Resolve-DnsName example.com -Type A
```

返回 `198.18.x.x` 说明 DNS 已走 fake-ip，即进入内核。

### 注意事项

- **FlClash 不运行就没有 DNS，上不了网**。退出前先按「回滚」章节恢复
- 换 WiFi 后 DHCP 会重新下发 DNS，需重设；因此恢复命令必须用 `-ResetServerAddresses`，不能写死具体网关
- 手工记录原值的做法不可复用，建议改用 `flclash-start.bat` 包装脚本自动切换与恢复（见第五章）

---

## M4：禁用 WLAN 的 IPv6

### 位置

WLAN 网卡 `ms_tcpip6` 协议绑定。

### 原始问题

WLAN 持有电信公网 IPv6 `2001:db8:0:1:...`，且有 `::/0` 默认路由，但实际不通（`getaddrinfo failed` + 握手超时）。两个后果：

1. 真实 IPv6 出口绕代理直连，本身是泄漏面
2. `net_check.py` 判为「有本机路由」而去探测，探不通只能记警告

### 判定依据

`net_check.py` 中的相关函数：

- `has_local_ipv6_route()`（第 428 行）：UDP connect 到 `2606:4700:4700::1111:443`，取源地址，非 unspecified / loopback / link-local 即返回 `True`
- `check_ipv6_exposure()`（第 1531 行）：第 1567–1570 行规定，仅当 `route_available is False` 且两条路径都失败时才判 PASS

因此要消除警告，只能让本机彻底没有可用 IPv6 源地址。

### 具体改动

```powershell
Disable-NetAdapterBinding -Name 'WLAN' -ComponentID ms_tcpip6
```

### 执行步骤

1. 确认当前 IPv6 地址：
   ```powershell
   Get-NetIPAddress -AddressFamily IPv6 | Where-Object {$_.IPAddress -notlike 'fe80*'}
   ```
2. 执行禁用命令
3. 等 3 秒确认绑定已关：
   ```powershell
   Get-NetAdapterBinding -Name 'WLAN' -ComponentID ms_tcpip6
   ```
   `Enabled` 应为 `False`

### 验证方法

- 第 4 项变为 `本机无路由，未测得 IPv6 出口`
- 源地址探测应返回 `OSError 10051`（网络不可达）：
  ```powershell
  python -c "import socket; s=socket.socket(socket.AF_INET6,socket.SOCK_DGRAM); s.connect(('2606:4700:4700::1111',443))"
  ```

### 注意事项

禁用后本机不再有 IPv6 出口，依赖 IPv6 的局域网服务会失效。可随时用 `Enable-NetAdapterBinding` 恢复。

---

## 二、整体验证

```bat
ccguard-check
```

期望输出：

```
结论: ✅ 正常 (5 正常 / 0 报错 / 0 警告；返回值: 0)
```

完整期望结果：

| 序号 | 检测项 | 期望状态 | 期望结果 |
|---|---|---|---|
| 1 | 出口 IP 与属性 | ✅ 正常 | 按实际出口 |
| 2 | Claude 专属链路 | ✅ 正常 | claude.ai 与 api 一致 |
| 3 | STUN / ICE 防漏 | ✅ 正常 | UDP 5/5 & TCP 3/3 (US) |
| 4 | IPv6 路径检查 | ✅ 正常 | 本机无路由，未测得 IPv6 出口 |
| 5 | DNS 解析器采样 | ✅ 正常 | US/Anycast，无 CN/HK |

实测两次连续运行结果一致。

**DNS 个数会浮动**：1~3 之间变化属正常。DoH 走任播就近接入，不同轮次可能落到不同边缘节点。判定依据是地域性质，不是个数，只要全是 US/Anycast、无 CN/HK 即为正常。

---

## 三、回滚

```powershell
# 恢复网卡 DNS：交回 DHCP 自动获取（不要写死旧网关地址）
Set-DnsClientServerAddress -InterfaceAlias 'WLAN' -ResetServerAddresses
ipconfig /flushdns

# 恢复 IPv6
Enable-NetAdapterBinding -Name 'WLAN' -ComponentID ms_tcpip6

# 恢复 FlClash 配置
Copy-Item "$env:APPDATA\com.follow\clash\profiles\378453338288558080.yaml.bak" `
          "$env:APPDATA\com.follow\clash\profiles\378453338288558080.yaml" -Force
```

执行完在 FlClash 里重载配置。

**紧急恢复**：FlClash 意外退出导致无法上网时，只需执行第一条 `-ResetServerAddresses` 即可恢复 DNS。

> **为什么用 `-ResetServerAddresses` 而不是改回 `192.168.0.1`**
>
> 写死网关地址在换网络后必然失效。实测踩过：拨号换网段后 WLAN 变成 `192.168.3.12`、网关 `192.168.3.1`，而 DNS 仍指 `192.168.0.1`，那个网段已不存在，所有域名解析超时——网页打不开，但 IP 直连正常。`-ResetServerAddresses` 交回 DHCP，换哪个网都能拿到当前网关，是唯一可复用的恢复方式。

---

## 四、完整配置文件

### 保存路径

```
%APPDATA%\com.follow\clash\profiles\378453338288558080.yaml
```

环境变量形式：

```
%APPDATA%\com.follow\clash\profiles\378453338288558080.yaml
```

### 关于复用

这是订阅生成的 profile，文件名随订阅变化。**更新订阅后该文件会被覆盖**。

建议把下面内容另存为 `防泄漏模板.yaml`（可放在同目录），每次订阅更新后把 `dns` 段和 `rules` 里的 STUN 行补回去。

### 完整内容

```yaml
dns:
  enable: true
  ipv6: false
  respect-rules: true
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  default-nameserver:
    - 223.5.5.5
    - 119.29.29.29
  proxy-server-nameserver:
    - https://doh.pub/dns-query
  nameserver:
    - https://1.1.1.1/dns-query
    - https://dns.google/dns-query

proxies:
  - name: Trojan-US
    type: trojan
    server: your-node.example.com
    port: 8443
    password: "<your-password>"
    network: tcp
    sni: your-node.example.com
    alpn:
      - h2
      - http/1.1
    client-fingerprint: chrome
    skip-cert-verify: false
    udp: true

proxy-groups:
  - name: 节点选择
    type: select
    proxies:
      - Trojan-US
      - DIRECT

rules:
  - DOMAIN-SUFFIX,google.com,节点选择
  - DOMAIN-SUFFIX,github.com,节点选择
  - DOMAIN,stun.miwifi.com,节点选择
  - GEOIP,CN,DIRECT
  - MATCH,节点选择
```

> ⚠️ 上面的节点信息已脱敏（`your-node.example.com` / `<your-password>`）。使用时替换为你自己的节点地址与密码，不要提交真实凭据。

### 关键参数作用

| 参数 | 值 | 作用 |
|---|---|---|
| `dns.enable` | `true` | 启用内核 DNS，TUN 才有劫持对象 |
| `dns.ipv6` | `false` | 不返回 AAAA 记录，配合禁用网卡 IPv6 |
| `dns.respect-rules` | `true` | **核心项**。DNS 查询按 `rules` 分流，境外域名经代理解析，解析器落到境外 |
| `dns.enhanced-mode` | `fake-ip` | 返回 `198.18.x` 假地址，真实解析延后到内核按域名匹配规则 |
| `dns.fake-ip-range` | `198.18.0.1/16` | 假地址池。TUN 的 DNS 地址 `198.18.0.2` 落在此段内 |
| `dns.default-nameserver` | `223.5.5.5`、`119.29.29.29` | 只用于解析 DoH 服务器域名，必须是纯 IP、国内可达 |
| `dns.proxy-server-nameserver` | `https://doh.pub/dns-query` | 解析代理节点域名。**不能省**，省了死循环断网 |
| `dns.nameserver` | `1.1.1.1`、`dns.google` 的 DoH | 主解析器，境外 DoH。实测采样为 US/Anycast |
| `rules[2]` | `DOMAIN,stun.miwifi.com,节点选择` | 国内 STUN 服务强制走代理，防 UDP 真实出口泄漏 |
| `rules[3]` | `GEOIP,CN,DIRECT` | 国内 IP 直连。必须排在上一条之后 |
| `rules[4]` | `MATCH,节点选择` | 兜底规则，未匹配流量全部走代理 |

---

## 五、自动化：DNS 切换包装脚本

### 为什么需要

M3 的改动有代价。网卡 DNS 固定在 `198.18.0.2`，FlClash 一退出就连域名都解析不了。手工维护有两个坑：

1. 忘记恢复。断网后要排查一轮才发现，而现象是「IP 能通、网页打不开」，容易误判
2. 按「改回原网关」的方式恢复。换网络后网关已经变了，写死旧地址照样断网（实测踩过，见第三章）

`flclash-start.bat` 把这件事做成闭环。启动时切过去，退出时按**原始状态**恢复。

### 文件位置

| 文件 | 作用 |
|---|---|
| `flclash-start.bat` | 入口。检查管理员权限后转调 PowerShell |
| `flclash_dns_guard.ps1` | 切换与恢复逻辑。必须以 UTF-8 with BOM 保存 |

PowerShell 的 BOM 不是风格问题。PowerShell 5.1 读取无 BOM 文件时按 ANSI 解析，中文字符串会乱码。改脚本时注意别把 BOM 去掉。

### 用法

```bat
flclash-start.bat                          :: 正常使用
flclash-start.bat -DryRun                  :: 只打印计划，不改配置、不启动程序
flclash-start.bat -Recover                 :: 脚本被强杀后，还原 DNS
flclash-start.bat -WaitSeconds 120 -InterfaceAlias WLAN
```

必须以管理员身份运行。非管理员时返回 `4`，不会修改任何配置。

### 它做了什么

| 步骤 | 动作 |
|---|---|
| 1 | 读注册表 `HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\{GUID}` 的 `EnableDHCP`，判定原 DNS 来自 DHCP 还是静态设置 |
| 2 | 状态写入 `%LOCALAPPDATA%\ccguard\dns-state.json` |
| 3 | 启动 FlClash。已在运行则跳过启动，直接接管 |
| 4 | 轮询等待 TUN 网卡，读取其 DNS 地址。网卡已出现但没下发 DNS 时，按 fake-ip 网段推断 `.2` |
| 5 | 把物理网卡 DNS 指向该地址，`Clear-DnsClientCache` 后立即解析验证 |
| 6 | 验证失败就地回滚，返回码 `5` |
| 7 | 等待结束，按第 1 步记录的状态恢复，删除状态文件 |

第 7 步的「结束」有两个判据：FlClash 进程退出，或 TUN 网卡消失超过 `-TunGoneSeconds`（默认 10 秒）。原因见下方设计说明。

### 四个关键设计

**恢复的是状态，不是地址。** `EnableDHCP=1` 时执行 `-ResetServerAddresses`，交回 DHCP；原本是静态地址才写回原来的列表。这样换网络后依然正确，直接避开了「写死网关」的坑。

**先落盘再动手。** 状态文件在修改 DNS 之前写入。脚本被强杀时 `finally` 不执行，可用 `-Recover` 读该文件还原。

**切换后立即验证。** 解析失败立刻回滚。不会停在一个断网状态等你发现。

**等待看 TUN，不只看进程。** 实测发现：FlClash 关闭窗口只是缩到托盘，进程仍在，但 TUN 网卡已拆除。只判断进程是否退出，脚本会一直等下去，而 DNS 指着已消失的内核地址，等于断网。所以等待循环同时监控 TUN，消失超过阈值就判定代理已关闭并恢复。

实测：把 TUN 网卡置为不可用、FlClash 进程保留，脚本在阈值到达后输出 `[提示] TUN 网卡已消失 10s，判定代理已关闭，恢复 DNS。`，随后 `[恢复] WLAN DNS 已交回 DHCP 自动获取`，状态文件删除，退出码 `0`，解析与网页访问恢复正常。

### 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `-InterfaceAlias` | 自动 | 物理网卡名。留空则取带默认路由、描述不含虚拟网卡关键词的网卡 |
| `-FlClashExe` | 自动 | FlClash 路径。留空则按常见安装位置或运行中进程推断；显式指定但不存在时报错退出 |
| `-WaitSeconds` | 90 | 等 TUN 就绪的最长秒数 |
| `-TunGoneSeconds` | 10 | TUN 消失持续多久判定代理已关闭 |
| `-DryRun` | 关 | 只打印计划 |
| `-Recover` | 关 | 只恢复 DNS，不启动程序 |
| `-KeepDns` | 关 | 退出后保留内核 DNS。仅调试用，会导致断网 |

### 返回码

| 码 | 含义 |
|---|---|
| `0` | 正常结束 |
| `1` | 脚本文件缺失（由 bat 判定） |
| `2` | 参数或环境错误，如网卡名、FlClash 路径不存在 |
| `3` | 规定时间内 TUN 未就绪，DNS 未修改 |
| `4` | 非管理员权限 |
| `5` | 切换后解析失败，已自动回滚 |

### 未覆盖

- **IPv6 绑定不处理**。仍按 M4 手工禁用与恢复
- **脚本被任务管理器强杀时不自动恢复**。用 `-Recover` 补救
- **FlClash 冷启动可能停在未连接状态**。需在界面点一下开启，脚本会继续等 TUN，直到 `-WaitSeconds` 超时

---

## 六、DNS 自愈守护

### 要解决的问题

M3 把 DNS 指向内核地址。只要 FlClash 没在运行，这个地址就无人应答。包装脚本能覆盖正常启停，但覆盖不了这些情况：

- 脚本被任务管理器强杀，`finally` 没执行
- 断电、蓝屏、进程崩溃
- 手工改过 DNS 之后忘了恢复

结果都是同一个：**FlClash 没开，网页打不开，但 ping IP 正常**。用户很难第一时间归因到 DNS。

### 判定条件

两个条件同时满足才动手：

1. 网卡 DNS 落在 `198.18.0.0/16`
2. 当前不存在 TUN 网卡

第一条限定了范围。`198.18.x` 是 fake-ip 段，正常情况下只由 TUN 提供。指向这个段而 TUN 不在，必然是残留。

第二条避免了误伤。TUN 还在说明内核在工作，此时 DNS 指向它是正确的。

不用「FlClash 进程是否存在」作判据，是因为换成其他 mihomo 客户端会失效。判网卡比判进程更本质。

### 动作

```powershell
Set-DnsClientServerAddress -InterfaceIndex <ifIndex> -ResetServerAddresses
Clear-DnsClientCache
```

交回 DHCP，不写死任何地址。修复后再读一次，若仍落在 `198.18.0.0/16` 则记失败，返回码 `1`。

### 部署

```bat
selfheal-setup.bat      :: 部署，需管理员权限
selfheal-remove.bat     :: 移除
```

`selfheal-setup.bat` 会先把脚本复制到 `%LOCALAPPDATA%\ccguard\lib\ccguard\`，再注册计划任务。重复执行是幂等的，会覆盖同名任务。也可以直接调脚本本身：

```powershell
$s = "$env:LOCALAPPDATA\ccguard\lib\ccguard\ccguard_dns_selfheal.ps1"
& $s -Install
& $s -Uninstall
```

任务定义要点：

| 项 | 值 |
|---|---|
| 任务名 | `CCGuard DNS Self-Heal` |
| 触发器 | `LogonTrigger` + `CalendarTrigger` 每 5 分钟无限重复 |
| 运行身份 | 当前用户，`HighestAvailable`，`InteractiveToken` |
| 动作 | `wscript.exe "<安装目录>\ccguard_dns_selfheal.vbs"` |
| 隐藏 | `Settings.Hidden = true` |
| 超时 | 2 分钟 |
| 多实例 | `IgnoreNew` |

三个实现上的坑，都是实测踩到的：

**直接调 `powershell.exe` 会闪窗。** `-WindowStyle Hidden` 是 PowerShell 在进程创建后才隐藏自身窗口，计划任务每次触发仍会先闪一个控制台窗口，每 5 分钟一次很扰人。改为 `wscript.exe` 拉起 VBS 启动器，以 `0`（隐藏）方式 `Run` 子进程，子进程从一开始就没有可见窗口。VBS 用 `ScriptFullName` 推导同目录的 ps1，不写死绝对路径，内容保持纯 ASCII。

**不能用 `schtasks`。** 部分环境把 `schtasks.exe` 列入程序黑名单，直接拒绝执行。改用 `Register-ScheduledTask`。

**`-RepetitionDuration` 不能取最大值。** `[TimeSpan]::MaxValue` 会生成 `P99999999DT23H59M59S`，超出任务计划 XML 的合法范围，报 `0x80041318`。改用 XML 定义，`Repetition` 只给 `Interval`、不给 `Duration`，即为无限重复。

### 手工操作

```powershell
$s = "$env:LOCALAPPDATA\ccguard\lib\ccguard\ccguard_dns_selfheal.ps1"

& $s -CheckOnly -Verbose      # 只读检查
& $s -Verbose                 # 运行一次并显示详情
& $s                          # 静默运行（计划任务用）

Get-Content "$env:LOCALAPPDATA\ccguard\dns-selfheal.log" -Tail 20
Unregister-ScheduledTask -TaskName 'CCGuard DNS Self-Heal' -Confirm:$false
```

### 返回码

| 码 | 含义 |
|---|---|
| `0` | 状态正常，或已修复 |
| `1` | 发现异常但修复后仍不合法，或修复抛错 |
| `4` | 非管理员权限 |

### 实测记录

| 步骤 | 结果 |
|---|---|
| 手工把 WLAN DNS 设为 `198.18.0.2` | 解析超时，网页打不开 |
| 触发计划任务 | `LastTaskResult = 0x0`，8 秒内完成 |
| 修复后 | DNS = `192.168.3.1`，解析恢复正常 |
| `selfheal-remove.bat` | 任务被移除，查询返回不存在 |
| `selfheal-setup.bat` 重新部署 | 任务恢复 `Ready`，2 个触发器 |

正常状态下静默运行无任何输出、不写日志，不留巡检痕迹。

### 未覆盖

- TUN 网卡存在但内核已失效（网卡残留）：判定条件不会触发。这种情况 FlClash 退出时通常会清理网卡，概率低
- IPv6 绑定不处理

---

## 七、一键开关

前面的 M1、M2 是配置文件层面的改动，一次改完长期有效；M3、M4 是系统设置，会随换网、重装、手动改动而失效。这一节把 M3、M4 和自愈守护打包成两个命令。

```bat
guard-status.bat      :: 只读查看，不需要管理员
guard-on.bat          :: 启用：接管 DNS + 禁用 IPv6 + 安装自愈守护
guard-off.bat         :: 关闭：全部还原到启用前的状态
```

### 什么时候开，什么时候不开

| 情况 | 建议 |
|---|---|
| 长期挂 FlClash 的 TUN，机器位置固定 | 开着 |
| 需要用 Claude，要堵住 DNS / UDP / IPv6 泄漏 | 开着 |
| FlClash 十天半月才开一次 | 不开。接管期间 FlClash 一停就断网 |
| 经常换 WiFi、插网线 | 不开。换网后 DHCP 重新下发，需重跑才能覆盖 |
| 用其他 VPN 或代理工具接管网络 | 不开。会和对方的网卡设置冲突 |
| 只是日常上网，不关心出口地域 | 不开 |

不确定时先跑 `guard-status.bat`，它是只读的，看完再决定。

### 启用做了什么

1. 检查 TUN 是否就绪。没连上直接拒绝，**不改任何配置**，返回码 `3`
2. 把每块物理网卡当前的 `EnableDHCP`、`NameServer`、IPv6 开关状态写入 `%LOCALAPPDATA%\ccguard\guard-state.json`
3. 网卡 DNS 指向 TUN 内核地址，禁用这些网卡的 `ms_tcpip6` 绑定
4. 安装自愈守护任务，验证域名解析。失败就地回滚，返回码 `5`

步骤 2 在步骤 3 之前，是因为脚本被强杀时还能按备份还原。

### 关闭做了什么

按备份**逆序**还原：先 DNS，再 IPv6，最后移除守护任务和启动器。

DNS 排第一，因为它是断网的直接原因。没有备份也能跑，按「交回 DHCP + 启用 IPv6」处理。

### 返回码

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 缺少 `ccguard_guard.ps1` |
| 2 | 没找到可处理的物理网卡 |
| 3 | TUN 未就绪，未做任何修改 |
| 4 | 非管理员权限 |
| 5 | 切换后解析失败，已自动回滚 |

### 覆盖边界

`guard-on.bat` 只处理**执行当时**的物理网卡。之后插网线、连新无线，新网卡不在备份里，需要重跑一次。`guard-off.bat` 遇到备份里没有的网卡，按 DHCP 与启用 IPv6 处理。

`ccguard_guard.ps1` 与第五节的 `flclash_dns_guard.ps1` 操作同一组网卡设置，**不要同时用**：前者管手动长期开关，后者管随 FlClash 启停自动切换。

### 实测记录

| 场景 | 结果 |
|---|---|
| TUN 未就绪时执行 `guard-on.bat` | 返回 `3`，DNS 与 IPv6 均未修改 |
| 无备份时执行 `guard-off.bat` | 两块网卡 DNS 交回 DHCP，IPv6 恢复启用，守护任务与启动器移除，解析正常，返回 `0` |
| `guard-status.bat` | 正确显示 TUN 状态、各网卡 DNS 与接管标记、IPv6 状态、守护安装情况 |

---

## 八、注意事项

1. **订阅更新会覆盖**。FlClash 的 profile 是订阅产物，更新后 `dns` 段和 STUN 规则会丢，需要重新补。
2. **FlClash 关闭即断网**。M3 让 DNS 依赖内核地址，先回滚再退出。
3. **换网络要重设**。新 WiFi 的 DHCP 会重新下发 DNS，需重跑 M3。
4. **以太网网卡仍指向 `8.8.8.8, 114.114.114.114`**。当前网卡断开，不影响检测。插网线后 DNS 会重新泄漏，届时按 M3 同样处理。
5. **出口仍是机房 IP**。`198.51.100.10` / AS36352 属 ColoCrossing 云机房。加 `--warn-datacenter` 会额外告警。这是客观属性，改配置消不掉。
6. **检查全绿不等于服务端接受**。CCGuard 只验证本机出口与泄漏面。Claude 服务端是否放行这套特征，无法在本机确认。

---

## 附：相关工具位置

| 项目 | 路径 |
|---|---|
| CCGuard 已安装 | `%LOCALAPPDATA%\ccguard` |
| CCGuard 命令入口 | `%LOCALAPPDATA%\ccguard\bin\ccguard-check.cmd`（另有 `-cli`、`-desktop`、`-kill`） |
| CCGuard 源码 | 本仓库根目录 |
| 检查脚本 | 仓库根目录 `net_check.py` |
| DNS 切换脚本 | 仓库根目录 `flclash-start.bat`、`flclash_dns_guard.ps1` |
| FlClash 实际加载配置 | `%APPDATA%\com.follow\clash\config.yaml`（由 profile 合并生成，勿手改） |
| 配置备份 | `%APPDATA%\com.follow\clash\profiles\378453338288558080.yaml.bak` |
| DNS 切换状态文件 | `%LOCALAPPDATA%\ccguard\dns-state.json`（运行时生成，正常退出后自动删除） |

---

*本说明书仅覆盖 2026-12-08 实际执行并验证成功的修改。未验证项（如真实启动 Claude Desktop、真实进程清理、受限用户场景）不在范围内。*
