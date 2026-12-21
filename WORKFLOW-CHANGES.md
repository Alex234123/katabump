# renew.yml 与 sing-box 的配合说明

## #107 根因

现行 workflow 的 Run 步骤是：

```yaml
run: python3 setup_proxy.py && xvfb-run ... python3 renew_sb.py
```

旧 `setup_proxy.py` 只写 `singbox.json`，workflow 里**没有安装、也没有启动
sing-box 的步骤**，所以 127.0.0.1:1080 无人监听，preflight 和浏览器都报
Connection refused / ERR_PROXY_CONNECTION_FAILED。

## 现在的修法（无需改 workflow）

`setup_proxy.py` 已改成自包含启动器，`python3 setup_proxy.py` 会依次：

1. 解析 NODE_LINK 生成配置（vless Reality 校验 uuid/pbk，fp 缺省补 chrome）；
2. 本机没有 sing-box 时下载官方 release v1.11.15 二进制；
3. `sing-box check -c singbox.json` 校验配置，失败打印报错并退出 1；
4. 以新会话常驻启动 `sing-box run`（日志 `singbox.log`，pid `singbox.pid`）；
5. 轮询 127.0.0.1:1080 最长 30 秒，进程早退/超时打印日志尾并退出 1；
6. 经代理请求 https://api.ipify.org 做出口健康检查（重试 5 次），
   不通打印日志尾并退出 1，不再假装成功继续跑。

所以现行 workflow 不用改，手动触发一轮即可验证。日志里应看到
`[proxy] sing-box listening on 127.0.0.1:1080` 和 `[proxy] egress via sing-box ok`，
之后 renew_sb.py 的 preflight 不应再 Connection refused。

## 可选：workflow 里显式拆步（更清楚，但非必需）

```yaml
    - name: Start sing-box proxy
      env:
        NODE_LINK: ${{ secrets.NODE_LINK }}
      run: python3 setup_proxy.py singbox.json

    - name: Run Renew Script
      id: renew_step
      env:
        USERS_JSON: ${{ secrets.USERS_JSON }}
        NODE_LINK: ${{ secrets.NODE_LINK }}
        TG_BOT_TOKEN: ${{ secrets.TG_BOT_TOKEN }}
        TG_CHAT_ID: ${{ secrets.TG_CHAT_ID }}
      run: xvfb-run --auto-servernum --server-args="-screen 0 1280x720x24" python3 renew_sb.py
```

注意：NODE_LINK 是单个节点分享链接，存仓库 Secret，不要写进代码。
只想生成配置不启动时设 `SETUP_PROXY_CONFIG_ONLY=1`。

## #109 根因与修法（reality verification failed）

DNS 修好后 sing-box 出口报 `reality verification failed`。排查确认
NODE_LINK 解析无误：server/port/uuid/flow/sni/fp/pbk/sid 与订阅节点
逐字段一致。真正原因是订阅节点带 `support-x25519mlkem768: true`：
现行 Xray Reality 服务端拒绝不带 X25519MLKEM768 key share 的
ClientHello，而 sing-box 的 Reality 客户端会去掉这个 share（节点
fp=firefox 也不带），所以被送去伪装站。备选 Premium 节点参数与
首选同构（同一 pbk/sid/mlkem），换节点没用。

修法：`setup_proxy.py` 换 mihomo 内核（订阅原生格式），Reality
outbound 写 `reality-opts.support-x25519mlkem768: true`，其余接口
不变（mixed 127.0.0.1:1080、自包含下载官方 release、配置校验、
出口健康检查、失败打日志尾退出 1）。workflow 不用改，Secret
不用换。日志应出现 `[proxy] egress via mihomo ok`。

## 自动订阅更新与节点筛选

节点会更新/失效，单节点 NODE_LINK 不够长期用。`setup_proxy.py` 现支持
`SUB_URL`（仓库 Secret 存订阅链接，不要写进代码）：每次运行拉最新订阅，
解析全部节点并评分（trojan+ws/443/正规 TLS 优先，家宽/商宽加分，
Reality mlkem 组因 #109/#110 两内核鉴权失败降到最后，公益/免费降权），
逐个起 mihomo 实测 egress，第一个通的保留，失败自动换下一个（最多 15 个）。
订阅全失败时回退 NODE_LINK。

workflow Run 步骤 env 需加一行：`SUB_URL: ${{ secrets.SUB_URL }}`
（与 NODE_LINK 并列）。requirements-sb.txt 已加 pyyaml 解析订阅。
日志应出现 `[proxy] subscription: N nodes`、`trying i/...`、
`egress via mihomo ok, selected: <节点名>`。
