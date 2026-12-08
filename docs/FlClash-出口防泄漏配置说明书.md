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
9. [注意事项](#五注意事项)

---

## 一、修改点总览

| # | 修改位置 | 原始问题 |
|---|---|---|
| M1 | FlClash profile 的 `dns` 段 | 无 `dns` 段，使用默认国内 DoH（doh.pub / alidns），DNS 全部 CN |
| M2 | FlClash profile 的 `rules` | `stun.miwifi.com` 命中 `GEOIP,CN,DIRECT`，UDP 从真实出口发出 |
| M3 | WLAN 网卡 DNS | 指向路由器 `192.168.0.1`，本地子网路由绕过 TUN，DNS 交给电信 |
| M4 | WLAN 网卡 IPv6 绑定 | 持有电信公网 IPv6 `240e:87c:c8a:...` 且绕代理直连，既是泄漏面又触发警告 |

**改动前后对比**：

| 检测项 | 改动前 | 改动后 |
|---|---|---|
| 出口 IP | `107.173.50.15` US | 不变 |
| Claude 链路 | US/ORD 一致 | 不变 |
| STUN 防漏 | `UDP 4/5 & TCP 3/3 (CN/US)` 报错 | `UDP 5/5 & TCP 3/3 (US)` 正常 |
| IPv6 路径 | 警告，本机未确认 | 正常，本机无路由 |
| DNS 解析器 | 10 个 CN（Chinanet） | 1~3 个 US/Anycast |
| 结论 | 报错，返回码 1 | 正常，返回码 0 |

---

## M1：FlClash 启用境外 DNS

### 位置

`%APPDATA%\com.follow\clash\profiles\378453338288558080.yaml`，文件开头（现第 1–14 行）。

完整路径：`C:\Users\Administrator\AppData\Roaming\com.follow\clash\profiles\378453338288558080.yaml`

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

`stun.miwifi.com` 解析出国内 IP，命中 `GEOIP,CN,DIRECT` 走直连。STUN 采样因此拿到真实出口 `203.168.22.22`（CN），该项报错。实测改前为 `UDP 4/5 & TCP 3/3 (CN/US)`。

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

1. 记录原值（本次为 `192.168.0.1`，已存于 `C:\Users\Administrator\ccguard-dns-backup.txt`）
2. 执行上面两条命令
3. 立刻验证解析与外网连通，确认没断网

### 验证方法

第 5 项应变为 `1 个 DNS / US | 4/4 轮 | ECS 一致`。

辅助验证：

```powershell
Resolve-DnsName example.com -Type A
```

返回 `198.18.x.x` 说明 DNS 已走 fake-ip，即进入内核。

### 注意事项

- **FlClash 不运行就没有 DNS，上不了网**。退出前先按「回滚」章节恢复
- 换 WiFi 后 DHCP 会重新下发 DNS，需重设
- 原值备份：`C:\Users\Administrator\ccguard-dns-backup.txt`，内容 `192.168.0.1`

---

## M4：禁用 WLAN 的 IPv6

### 位置

WLAN 网卡 `ms_tcpip6` 协议绑定。

### 原始问题

WLAN 持有电信公网 IPv6 `240e:87c:c8a:8841:...`，且有 `::/0` 默认路由，但实际不通（`getaddrinfo failed` + 握手超时）。两个后果：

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
# 恢复网卡 DNS
Set-DnsClientServerAddress -InterfaceAlias 'WLAN' -ServerAddresses 192.168.0.1

# 恢复 IPv6
Enable-NetAdapterBinding -Name 'WLAN' -ComponentID ms_tcpip6

# 恢复 FlClash 配置
Copy-Item "$env:APPDATA\com.follow\clash\profiles\378453338288558080.yaml.bak" `
          "$env:APPDATA\com.follow\clash\profiles\378453338288558080.yaml" -Force
```

执行完在 FlClash 里重载配置。

**紧急恢复**：FlClash 意外退出导致无法上网时，只需执行第一条命令即可恢复 DNS。

---

## 四、完整配置文件

### 保存路径

```
C:\Users\Administrator\AppData\Roaming\com.follow\clash\profiles\378453338288558080.yaml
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

## 五、注意事项

1. **订阅更新会覆盖**。FlClash 的 profile 是订阅产物，更新后 `dns` 段和 STUN 规则会丢，需要重新补。
2. **FlClash 关闭即断网**。M3 让 DNS 依赖内核地址，先回滚再退出。
3. **换网络要重设**。新 WiFi 的 DHCP 会重新下发 DNS，需重跑 M3。
4. **以太网网卡仍指向 `8.8.8.8, 114.114.114.114`**。当前网卡断开，不影响检测。插网线后 DNS 会重新泄漏，届时按 M3 同样处理。
5. **出口仍是机房 IP**。`107.173.50.15` / AS36352 属 ColoCrossing 云机房。加 `--warn-datacenter` 会额外告警。这是客观属性，改配置消不掉。
6. **检查全绿不等于服务端接受**。CCGuard 只验证本机出口与泄漏面。Claude 服务端是否放行这套特征，无法在本机确认。

---

## 附：相关工具位置

| 项目 | 路径 |
|---|---|
| CCGuard 已安装 | `%LOCALAPPDATA%\ccguard` |
| CCGuard 命令入口 | `%LOCALAPPDATA%\ccguard\bin\ccguard-check.cmd`（另有 `-cli`、`-desktop`、`-kill`） |
| CCGuard 源码 | `E:\26src\lib-fuxx-claude` |
| 检查脚本 | `E:\26src\lib-fuxx-claude\net_check.py` |
| FlClash 实际加载配置 | `%APPDATA%\com.follow\clash\config.yaml`（由 profile 合并生成，勿手改） |
| 配置备份 | `%APPDATA%\com.follow\clash\profiles\378453338288558080.yaml.bak` |
| DNS 原值备份 | `C:\Users\Administrator\ccguard-dns-backup.txt` |

---

*本说明书仅覆盖 2026-12-08 实际执行并验证成功的修改。未验证项（如真实启动 Claude Desktop、真实进程清理、受限用户场景）不在范围内。*
