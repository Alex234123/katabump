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
