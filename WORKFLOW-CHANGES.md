# renew.yml 需要的改动（连接器推不了 workflow，需浏览器编辑）

把 Install Dependencies 和 Run Renew Script 两步换成下面这样，其余
（schedule / permissions / concurrency / Upload Screenshots /
Update Run Status）保持不变。expiry.json 仍由脚本写、状态步提交。

```yaml
    - name: Setup Python
      uses: actions/setup-python@v5
      with:
        python-version: '3.12'

    - name: Install Dependencies
      run: |
        sudo apt-get update
        sudo apt-get install -y xvfb
        pip install -r requirements-sb.txt
        # sing-box 官方 release 二进制（固定版本，勿用远程脚本管道执行）
        curl -fsSL -o sing-box.tar.gz https://github.com/SagerNet/sing-box/releases/download/v1.11.15/sing-box-1.11.15-linux-amd64.tar.gz
        tar xzf sing-box.tar.gz
        sudo install -m 755 sing-box-1.11.15-linux-amd64/sing-box /usr/local/bin/sing-box
        sing-box version

    - name: Start sing-box proxy
      env:
        NODE_LINK: ${{ secrets.NODE_LINK }}
      run: |
        if [ -n "$NODE_LINK" ]; then
          python3 setup_proxy.py singbox.json
          sing-box check -c singbox.json
          nohup sing-box run -c singbox.json > singbox.log 2>&1 &
          for i in $(seq 1 15); do
            curl -fsS -x http://127.0.0.1:1080 https://api.ipify.org && break || sleep 1
          done
          echo
        else
          echo "NODE_LINK secret not set, running without proxy"
        fi

    - name: Run Renew Script
      id: renew_step
      env:
        USERS_JSON: ${{ secrets.USERS_JSON }}
        NODE_LINK: ${{ secrets.NODE_LINK }}
        TG_BOT_TOKEN: ${{ secrets.TG_BOT_TOKEN }}
        TG_CHAT_ID: ${{ secrets.TG_CHAT_ID }}
      run: xvfb-run --auto-servernum --server-args="-screen 0 1280x720x24" python3 renew_sb.py
```

注意：
- sing-box 版本号按当时最新稳定版调整，下载地址为官方 GitHub release。
- NODE_LINK 是单个节点分享链接（vless://...），存仓库 Secret，不要写进代码。
- 旧 Node 步骤（setup-node / npm / playwright）和 action_renew.js 不再需要，
  但先保留文件，验证新路径成功后再删。
