const { chromium } = require('playwright-extra');
const stealth = require('puppeteer-extra-plugin-stealth')();
const axios = require('axios');
const fs = require('fs');
const path = require('path');
const { spawn, exec } = require('child_process');
const http = require('http');
const crypto = require('crypto');

const TG_BOT_TOKEN = process.env.TG_BOT_TOKEN;
const TG_CHAT_ID = process.env.TG_CHAT_ID;

async function sendTelegramMessage(message, imagePath = null) {
    if (!TG_BOT_TOKEN || !TG_CHAT_ID) return;

    // 1. 发送文字消息
    try {
        const url = `https://api.telegram.org/bot${TG_BOT_TOKEN}/sendMessage`;
        await axios.post(url, {
            chat_id: TG_CHAT_ID,
            text: message,
            parse_mode: 'Markdown'
        });
        console.log('[Telegram] Message sent.');
    } catch (e) {
        console.error('[Telegram] Failed to send message:', e.message);
    }

    // 2. 发送图片 (如果有)
    if (imagePath && fs.existsSync(imagePath)) {
        console.log('[Telegram] Sending photo...');
        // 使用 curl 发送图片，避免引入额外的 multipart 依赖
        // 注意：Windows 本地测试可能需要环境支持 curl，GitHub Actions (Ubuntu) 默认支持
        const cmd = `curl -s -X POST "https://api.telegram.org/bot${TG_BOT_TOKEN}/sendPhoto" -F chat_id="${TG_CHAT_ID}" -F photo="@${imagePath}"`;
        await new Promise(resolve => {
            exec(cmd, (err) => {
                if (err) console.error('[Telegram] Failed to send photo via curl:', err.message);
                else console.log('[Telegram] Photo sent.');
                resolve();
            });
        });
    }
}

// 启用 stealth 插件
chromium.use(stealth);

// GitHub Actions 环境下的 Chrome 路径 (通常是 google-chrome)
const CHROME_PATH = process.env.CHROME_PATH || '/usr/bin/google-chrome';
const DEBUG_PORT = 9222;

// 确保 localhost 不走代理
process.env.NO_PROXY = 'localhost,127.0.0.1';

// --- Proxy Configuration ---
const HTTP_PROXY = process.env.HTTP_PROXY;
let PROXY_CONFIG = null;

if (HTTP_PROXY) {
    try {
        const proxyUrl = new URL(HTTP_PROXY);
        PROXY_CONFIG = {
            server: `${proxyUrl.protocol}//${proxyUrl.hostname}:${proxyUrl.port}`,
            username: proxyUrl.username ? decodeURIComponent(proxyUrl.username) : undefined,
            password: proxyUrl.password ? decodeURIComponent(proxyUrl.password) : undefined
        };
        console.log(`[代理] 检测到配置: 服务器=${PROXY_CONFIG.server}, 认证=${PROXY_CONFIG.username ? '是' : '否'}`);
    } catch (e) {
        console.error('[代理] TODO HTTP_PROXY 格式无效。期望格式: http://user:pass@host:port 或 http://host:port');
        process.exit(1);
    }
}

// --- INJECTED_SCRIPT ---
const INJECTED_SCRIPT = `
(function() {
    if (window.self === window.top) return;

    // 1. 模拟鼠标屏幕坐标
    try {
        function getRandomInt(min, max) {
            return Math.floor(Math.random() * (max - min + 1)) + min;
        }
        let screenX = getRandomInt(800, 1200);
        let screenY = getRandomInt(400, 600);
        
        Object.defineProperty(MouseEvent.prototype, 'screenX', { value: screenX });
        Object.defineProperty(MouseEvent.prototype, 'screenY', { value: screenY });
    } catch (e) { }

    // 2. 简单的 attachShadow Hook
    try {
        const originalAttachShadow = Element.prototype.attachShadow;
        
        Element.prototype.attachShadow = function(init) {
            const shadowRoot = originalAttachShadow.call(this, init);
            
            if (shadowRoot) {
                const checkAndReport = () => {
                    const checkbox = shadowRoot.querySelector('input[type="checkbox"]');
                    if (checkbox) {
                        const rect = checkbox.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0 && window.innerWidth > 0 && window.innerHeight > 0) {
                            const xRatio = (rect.left + rect.width / 2) / window.innerWidth;
                            const yRatio = (rect.top + rect.height / 2) / window.innerHeight;
                            window.__turnstile_data = { xRatio, yRatio };
                            return true;
                        }
                    }
                    return false;
                };

                if (!checkAndReport()) {
                    const observer = new MutationObserver(() => {
                        if (checkAndReport()) observer.disconnect();
                    });
                    observer.observe(shadowRoot, { childList: true, subtree: true });
                }
            }
            return shadowRoot;
        };
    } catch (e) {
        console.error('[注入] Hook attachShadow 失败:', e);
    }
})();
`;

// 辅助函数：检测代理是否可用
async function checkProxy() {
    if (!PROXY_CONFIG) return true;

    console.log('[代理] 正在验证代理连接...');
    try {
        const axiosConfig = {
            proxy: {
                protocol: 'http',
                host: new URL(PROXY_CONFIG.server).hostname,
                port: new URL(PROXY_CONFIG.server).port,
            },
            timeout: 10000
        };

        if (PROXY_CONFIG.username && PROXY_CONFIG.password) {
            axiosConfig.proxy.auth = {
                username: PROXY_CONFIG.username,
                password: PROXY_CONFIG.password
            };
        }

        await axios.get('https://www.google.com', axiosConfig);
        console.log('[代理] 连接成功！');
        return true;
    } catch (error) {
        console.error(`[代理] 连接失败: ${error.message}`);
        return false;
    }
}

function checkPort(port) {
    return new Promise((resolve) => {
        const req = http.get(`http://localhost:${port}/json/version`, (res) => {
            resolve(true);
        });
        req.on('error', () => resolve(false));
        req.end();
    });
}

async function launchChrome() {
    console.log('检查 Chrome 是否已在端口 ' + DEBUG_PORT + ' 上运行...');
    if (await checkPort(DEBUG_PORT)) {
        console.log('Chrome 已开启。');
        return;
    }

    console.log(`正在启动 Chrome (路径: ${CHROME_PATH})...`);

    const args = [
        `--remote-debugging-port=${DEBUG_PORT}`,
        '--no-first-run',
        '--no-default-browser-check',
        // '--headless=new', // (已被注释) 使用 xvfb-run 时不需要 headless 模式，这样可以模拟有头浏览器增加成功率
        '--disable-gpu',
        '--window-size=1280,720',
        '--no-sandbox',
        '--disable-setuid-sandbox',
        '--user-data-dir=/tmp/chrome_user_data' // 必须指定用户数据目录，否则远程调试可能失败
    ];

    if (PROXY_CONFIG) {
        args.push(`--proxy-server=${PROXY_CONFIG.server}`);
        args.push('--proxy-bypass-list=<-loopback>');
    }
    // 添加针对 Linux 环境的额外稳定性参数
    args.push('--disable-dev-shm-usage'); // 避免共享内存不足


    const chrome = spawn(CHROME_PATH, args, {
        detached: true,
        stdio: 'ignore'
    });
    chrome.unref();

    console.log('正在等待 Chrome 初始化...');
    for (let i = 0; i < 20; i++) {
        if (await checkPort(DEBUG_PORT)) break;
        await new Promise(r => setTimeout(r, 1000));
    }

    if (!await checkPort(DEBUG_PORT)) {
        console.error('Chrome 无法在端口 ' + DEBUG_PORT + ' 上启动');
        throw new Error('Chrome 启动失败');
    }
}

function getUsers() {
    // 从环境变量读取 JSON 字符串
    // GitHub Actions Secret: USERS_JSON = [{"username":..., "password":...}]
    try {
        if (process.env.USERS_JSON) {
            const parsed = JSON.parse(process.env.USERS_JSON);
            const users = Array.isArray(parsed) ? parsed : (parsed.users || []);
            
            // --- GitHub 原生 Secret Masking ---
            // 通知 GitHub Actions runner 将所有用户名和密码进行掩码，日志中一旦出现均自动替换为 ***
            users.forEach(u => {
                if (u.username && u.username.length > 2) {
                    console.log(`::add-mask::${u.username}`);
                }
                if (u.cookie) console.log(`::add-mask::${u.cookie}`);
                if (u.katabump_s) console.log(`::add-mask::${u.katabump_s}`);
                if (u.password && u.password.length > 2) {
                    console.log(`::add-mask::${u.password}`);
                }
            });

            return users;
        }
    } catch (e) {
        console.error('解析 USERS_JSON 环境变量错误:', e);
    }
    return [];
}

// ==================== expiry.json support (server-manager) ====================
// 只有 Action 能看到 KataBump 后台, 所以它在每次运行时收集每个服务器的数据,
// 写到仓库根目录的 expiry.json 里; 服务器端的机器人只读这个文件来决定何时触发 Action。
// 注意: 这里绝不写密码; 账号邮箱只写掩码形式。

// 输出北京时间的 ISO 时间, 如 2026-12-05T14:30:00+08:00
function beijingISO(d) {
    const date = d instanceof Date ? d : new Date(d);
    return new Date(date.getTime() + 8 * 3600 * 1000).toISOString().replace('Z', '+08:00');
}

// 邮箱掩码: jiajinfeng8@gmail.com -> j***@gmail.com
function maskEmail(email) {
    const s = String(email || '');
    const at = s.indexOf('@');
    if (at <= 0) return s ? s[0] + '***' : '***';
    return s[0] + '***@' + s.slice(at + 1);
}

// 把人类可读的日期 ("Dec 10, 2026" / "2026-12-10" / "10 Dec 2026" 等) 转成 "YYYY-MM-DD"; 解析失败返回 null
const MONTHS = { jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11 };

function normalizeDate(str) {
    if (!str) return null;
    const s = String(str).trim();
    if (!s || /unknown/i.test(s)) return null;
    const cn = s.match(/(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日/);
    if (cn) return `${cn[1]}-${String(+cn[2]).padStart(2,'0')}-${String(+cn[3]).padStart(2,'0')}`;
    const m = s.match(/([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}|\d{1,2}\/\d{1,2}|[A-Za-z]{3,9}\s+\d{1,2})/);
    const chunk = m ? m[1] : s;
    const now = new Date();
    const curY = now.getUTCFullYear();
    const iso = (y, mo, da) => `${y}-${String(mo + 1).padStart(2, '0')}-${String(da).padStart(2, '0')}`;
    // 全部按 UTC 解析: 本地时区解析 "Dec 8" 这类日期会在 UTC+8 下把日期推前一天
    // YYYY-MM-DD 或 YYYY/MM/DD
    const ymd = chunk.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$/);
    if (ymd) return iso(+ymd[1], +ymd[2] - 1, +ymd[3]);
    // 月名在前: "Dec 8" / "December 8, 2026"
    const mn = chunk.match(/^([A-Za-z]{3,9})\s+(\d{1,2}),?\s*(\d{4})?$/);
    if (mn) {
        const mo = MONTHS[mn[1].slice(0, 3).toLowerCase()];
        if (mo === undefined) return null;
        const y = mn[3] ? +mn[3] : curY;
        let d = new Date(Date.UTC(y, mo, +mn[2]));
        // 无年份且已过去 (下次可续期日在未来) -> 顺延到明年
        if (!mn[3] && d < now) d = new Date(Date.UTC(y + 1, mo, +mn[2]));
        return d.toISOString().slice(0, 10);
    }
    // 日在前: "8 Dec" / "8 December 2026"
    const dm = chunk.match(/^(\d{1,2})\s+([A-Za-z]{3,9})\s*(\d{4})?$/);
    if (dm) {
        const mo = MONTHS[dm[2].slice(0, 3).toLowerCase()];
        if (mo === undefined) return null;
        const y = dm[3] ? +dm[3] : curY;
        let d = new Date(Date.UTC(y, mo, +dm[1]));
        if (!dm[3] && d < now) d = new Date(Date.UTC(y + 1, mo, +dm[1]));
        return d.toISOString().slice(0, 10);
    }
    // MM/DD, 无年份: JS 的 Date.parse 会默认成 2001 年, 必须手动补年份
    const md = chunk.match(/^(\d{1,2})\/(\d{1,2})$/);
    if (md) {
        let d = new Date(Date.UTC(curY, +md[1] - 1, +md[2]));
        if (d < now) d = new Date(Date.UTC(curY + 1, +md[1] - 1, +md[2]));
        return d.toISOString().slice(0, 10);
    }
    const t = Date.parse(chunk);
    if (Number.isNaN(t)) return null;
    const d = new Date(t);
    return iso(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate());
}

// 纯文本提取 (可单元测试): 从后台页面的可见文本里找到期日和在线状态, 全部尽力而为, 找不到就是 null
function extractServerInfoFromText(text) {
    const out = { name: null, expiry: null, online: null };
    if (!text) return out;
    const flat = String(text).replace(/\s+/g, ' ');
    // 到期日: 在 "expir*" / "renew" 关键词后 160 个字符内找日期
    for (const kw of ['expir', 'renew', '到期', '过期', '续期', '有效期']) {
        const idx = flat.toLowerCase().indexOf(kw);
        if (idx === -1) continue;
        const win = flat.slice(idx, idx + 160);
        const dm = win.match(/(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}[-/]\d{1,2}[-/]\d{1,2}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})/);
        if (dm) {
            out.expiry = normalizeDate(dm[1]);
            if (out.expiry) break;
        }
    }
    // 在线状态: "status" 附近的 online/offline; 找不到就看页面前 400 字有没有独立的 Online/Offline
    const sm = flat.match(/status[^A-Za-z]{0,12}(online|offline)/i) || flat.match(/状态[^\u4e00-\u9fa5]{0,6}(在线|离线)/);
    if (sm) out.online = /^(online|在线)$/i.test(sm[1]);
    else if (/\bonline\b/i.test(flat.slice(0, 400))) out.online = true;
    else if (/\boffline\b/i.test(flat.slice(0, 400))) out.online = false;
    return out;
}

// 读取当前后台页面 (服务器详情页) 的名字/到期日/在线状态。防御性: 永远不抛异常。
async function extractServerInfo(page) {
    const out = { name: null, expiry: null, online: null };
    try {
        const text = await page.evaluate(() => (document.body ? document.body.innerText : '')).catch(() => '');
        const fromText = extractServerInfoFromText(text);
        out.expiry = fromText.expiry;
        out.online = fromText.online;
        // 名字优先取页面主标题 h1, 其次取 document title (排除纯 "KataBump" 的标题)
        try {
            const h1 = await page.locator('h1').first().innerText({ timeout: 3000 }).catch(() => null);
            if (h1 && h1.trim()) out.name = h1.trim().slice(0, 100);
        } catch (e) { /* ignore */ }
        if (!out.name) {
            try {
                const t = await page.title().catch(() => '');
                if (t && t.trim() && !/katabump/i.test(t)) out.name = t.trim().slice(0, 100);
            } catch (e) { /* ignore */ }
        }
    } catch (e) {
        console.log('[expiry] 提取服务器信息失败:', e.message);
    }
    return out;
}

function writeExpiryJson(records) {
    const payload = {
        updatedAt: beijingISO(new Date()),
        servers: records,
    };
    const file = path.join(__dirname, 'expiry.json');
    fs.writeFileSync(file, JSON.stringify(payload, null, 2) + '\n', 'utf8');
    console.log(`[expiry] 已写入 ${file} (${records.length} 条服务器记录)`);
}
// ================== expiry.json support 结束 ==================

// ===== Cookie + Altcha 直连续期 (思路参考 dxs1256/katabump-autorenew) =====
// 登录页 Turnstile 在 Actions runner 上不发 token; 但已登录 cookie 可直接调
// /api-client/renew, 人机校验是 Altcha PoW (SHA256), 本地可解, 无需浏览器。
async function cookieRenew(user, record) {
    const cookie = user.cookie || user.katabump_s;
    if (!cookie) return false;
    const base = 'https://dashboard.katabump.com';
    const headers = { Cookie: `katabump_s=${cookie}`, 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36' };
    const get = async (url) => axios.get(url, { headers, maxRedirects: 0, validateStatus: () => true });
    let serverId = user.server_id || user.serverId;
    if (!serverId) {
        const dash = await get(base + '/dashboard');
        const m = String(dash.data).match(/\/servers\/edit\?id=(\d+)/);
        if (!m) { console.log('[cookie] dashboard 未找到服务器, cookie 可能失效 status=' + dash.status); return false; }
        serverId = m[1];
    }
    const edit = await get(`${base}/servers/edit?id=${serverId}`);
    if (edit.status !== 200) { console.log('[cookie] edit 页 status=' + edit.status + ' cookie 可能失效'); return false; }
    const html = String(edit.data);
    const csrf = (html.match(/name=["']csrf["'][^>]*value=["']([^"']+)["']/) || html.match(/csrf[^a-z0-9]{0,20}([a-f0-9]{32,})/i) || [])[1];
    const info = extractServerInfoFromText(html.replace(/<[^>]+>/g, ' '));
    if (info.expiry) record.expiry = info.expiry;
    const nameM = html.match(/<h1[^>]*>([^<]+)<\/h1>/i);
    if (nameM) record.name = nameM[1].trim().slice(0,100);
    if (!csrf) { console.log('[cookie] 未提取到 csrf'); return false; }
    const ch = await get(base + '/api-client/altcha-challenge');
    const { challenge, salt, maxnumber } = ch.data || {};
    if (!challenge) { console.log('[cookie] altcha challenge 异常'); return false; }
    let n = -1;
    for (let i = 0; i <= (maxnumber || 500000); i++) {
        if (crypto.createHash('sha256').update(salt + String(i)).digest('hex') === challenge) { n = i; break; }
    }
    if (n < 0) { console.log('[cookie] altcha 求解失败'); return false; }
    const altcha = Buffer.from(JSON.stringify({ algorithm: 'SHA-256', challenge, number: n, salt, signature: ch.data.signature, took: 0 })).toString('base64');
    const body = new URLSearchParams({ csrf, altcha }).toString();
    const res = await axios.post(`${base}/api-client/renew?id=${serverId}`, body, { headers: { ...headers, 'Content-Type': 'application/x-www-form-urlencoded' }, maxRedirects: 0, validateStatus: () => true });
    const loc = decodeURIComponent(res.headers.location || '');
    console.log('[cookie] renew status=' + res.status + ' location 含 renew=' + (loc.includes('renew=success') ? 'success' : loc.includes('renew-error') ? 'error' : 'other'));
    // 续期后重读到期日
    const edit2 = await get(`${base}/servers/edit?id=${serverId}`);
    const info2 = extractServerInfoFromText(String(edit2.data).replace(/<[^>]+>/g, ' '));
    if (info2.expiry) record.expiry = info2.expiry;
    if (loc.includes('renew=success')) { record.lastResult = 'success'; return true; }
    if (loc.includes('renew-error')) { record.lastResult = 'not-yet'; return true; } // 未到窗口, 但已读到数据
    return !!record.expiry;
}


async function attemptTurnstileCdp(page) {
    const frames = page.frames();
    for (const frame of frames) {
        try {
            const data = await frame.evaluate(() => window.__turnstile_data).catch(() => null);

            if (data) {
                console.log('>> 在 frame 中发现 Turnstile。比例:', data);

                const iframeElement = await frame.frameElement();
                if (!iframeElement) continue;

                const box = await iframeElement.boundingBox();
                if (!box) continue;

                const clickX = box.x + (box.width * data.xRatio);
                const clickY = box.y + (box.height * data.yRatio);

                console.log(`>> 计算点击坐标: (${clickX.toFixed(2)}, ${clickY.toFixed(2)})`);

                const client = await page.context().newCDPSession(page);

                await client.send('Input.dispatchMouseEvent', {
                    type: 'mousePressed',
                    x: clickX,
                    y: clickY,
                    button: 'left',
                    clickCount: 1
                });

                await new Promise(r => setTimeout(r, 50 + Math.random() * 100));

                await client.send('Input.dispatchMouseEvent', {
                    type: 'mouseReleased',
                    x: clickX,
                    y: clickY,
                    button: 'left',
                    clickCount: 1
                });

                console.log('>> CDP 点击已发送。');
                await client.detach();
                return true;
            }
        } catch (e) { }
    }
    return false;
}


// --- Debug snapshot: log URL/title/text + screenshot (never logs credentials) ---
async function debugSnapshot(page, label, idx, username) {
    try {
        const url = page.url();
        const title = await page.title().catch(() => '');
        let text = await page.evaluate(() => document.body ? document.body.innerText : '').catch(() => '');
        if (username) text = text.split(username).join('***');
        text = text.replace(/\s+/g, ' ').slice(0, 600);
        console.log(`[debug:${label}] url=${url} title=${title}`);
        console.log(`[debug:${label}] text=${text}`);
        const dir = path.join(process.cwd(), 'screenshots');
        fs.mkdirSync(dir, { recursive: true });
        const shot = path.join(dir, `user_${idx + 1}_${label}.png`);
        await page.screenshot({ path: shot, fullPage: true }).catch(e => console.log('[debug] screenshot failed:', e.message));
        console.log(`[debug:${label}] screenshot=${shot}`);
        return shot;
    } catch (e) { console.log('[debug] snapshot failed:', e.message); return null; }
}

async function turnstileTokenLen(page) {
    try {
        return await page.evaluate(() => {
            const els = document.querySelectorAll('input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
            let m = 0; els.forEach(e => { m = Math.max(m, (e.value || '').length); });
            return m;
        });
    } catch (e) { return 0; }
}

// Click Turnstile once, then wait for token; re-click only if no token after 15s. Max ~60s.
async function solveTurnstile(page, label) {
    let lastClick = 0;
    for (let sec = 0; sec < 60; sec++) {
        const len = await turnstileTokenLen(page);
        if (len > 20) { console.log(`[turnstile:${label}] token ready (len=${len}) after ${sec}s`); return true; }
        if (sec - lastClick >= 15 || (lastClick === 0 && sec % 3 === 0)) {
            const clicked = await attemptTurnstileCdp(page);
            console.log(`[turnstile:${label}] t=${sec}s tokenLen=${len} click=${clicked}`);
            if (clicked) lastClick = sec; else if (sec > 30) { console.log(`[turnstile:${label}] no widget found, giving up`); return false; }
        }
        await page.waitForTimeout(1000);
    }
    console.log(`[turnstile:${label}] timeout, tokenLen=${await turnstileTokenLen(page)}`);
    return false;
}

(async () => {
    const users = getUsers();
    if (users.length === 0) {
        console.log('未在 process.env.USERS_JSON 中找到用户');
        process.exit(1);
    }

    if (PROXY_CONFIG) {
        const isValid = await checkProxy();
        if (!isValid) {
            console.error('[代理] 代理无效，终止运行。');
            process.exit(1);
        }
    }

    await launchChrome();

    console.log(`正在连接 Chrome...`);
    let browser;
    for (let k = 0; k < 5; k++) {
        try {
            browser = await chromium.connectOverCDP(`http://localhost:${DEBUG_PORT}`);
            console.log('连接成功！');
            break;
        } catch (e) {
            console.log(`连接尝试 ${k + 1} 失败。2秒后重试...`);
            await new Promise(r => setTimeout(r, 2000));
        }
    }

    if (!browser) {
        console.error('连接失败。退出。');
        process.exit(1);
    }

    const context = browser.contexts()[0];
    let page = context.pages().length > 0 ? context.pages()[0] : await context.newPage();
    page.setDefaultTimeout(60000);

    if (PROXY_CONFIG && PROXY_CONFIG.username) {
        console.log('[代理] 正在设置认证...');
        await context.setHTTPCredentials({
            username: PROXY_CONFIG.username,
            password: PROXY_CONFIG.password
        });
    } else {
        await context.setHTTPCredentials(null);
    }

    await page.addInitScript(INJECTED_SCRIPT);
    console.log('注入脚本已添加。');

    // 收集本轮所有账号的服务器记录, 最后统一写 expiry.json
    const serverRecords = [];

    for (let i = 0; i < users.length; i++) {
        const user = users[i];
        console.log(`\n=== 正在处理用户 ${i + 1}/${users.length} ===`); // 隐去具体邮箱 logging

        // 本轮该账号对应的服务器记录 (写入 expiry.json 用; 邮箱做掩码, 绝不写密码)
        const record = {
            account: maskEmail(user.username || ''),
            name: null,
            expiry: null,
            nextRenewable: null,
            online: null,
            lastResult: 'failed',
            lastCheck: beijingISO(new Date()),
        };
        const finishRecord = () => {
            record.lastCheck = beijingISO(new Date());
            serverRecords.push(record);
        };

        if (user.cookie || user.katabump_s) {
            try { if (await cookieRenew(user, record)) { finishRecord(); continue; } console.log('[cookie] 直连未成功, 回退浏览器登录'); } catch(e){ console.log('[cookie] 直连异常:', e.message); }
        }
        try {
            if (page.isClosed()) {
                page = await context.newPage();
                // Context credentials apply
                await page.addInitScript(INJECTED_SCRIPT);
            }

            // --- 登录逻辑 (简略版，逻辑一致) ---
            if (page.url().includes('dashboard')) {
                await page.goto('https://dashboard.katabump.com/auth/logout');
                await page.waitForTimeout(2000);
            }
            // 总是先去登录页
            await page.goto('https://dashboard.katabump.com/auth/login');
            await page.waitForTimeout(2000);
            if (page.url().includes('dashboard')) {
                // 如果登出没成功，再次登出
                await page.goto('https://dashboard.katabump.com/auth/logout');
                await page.waitForTimeout(2000);
                await page.goto('https://dashboard.katabump.com/auth/login');
            }

            console.log('正在输入凭据...');
            let loggedIn = false;
            for (let loginAttempt = 1; loginAttempt <= 3 && !loggedIn; loginAttempt++) {
                try {
                    if (loginAttempt > 1) {
                        await page.goto('https://dashboard.katabump.com/auth/login');
                        await page.waitForTimeout(2000);
                    }
                    const emailInput = page.getByRole('textbox', { name: /Email|邮箱/ });
                    await emailInput.waitFor({ state: 'visible', timeout: 10000 });
                    await emailInput.fill(user.username);
                    const pwdInput = page.getByRole('textbox', { name: /Password|密码/ });
                    await pwdInput.fill(user.password);
                    await page.waitForTimeout(500);
                    const tsOk = await solveTurnstile(page, `login${loginAttempt}`);
                    console.log(`[login] attempt=${loginAttempt} turnstile=${tsOk}`);
                    await page.getByRole('button', { name: /^(Login|登录)$/ }).click();
                    // wait until we leave /auth/login (up to 25s)
                    for (let w = 0; w < 25; w++) {
                        await page.waitForTimeout(1000);
                        if (!page.url().includes('/auth/login')) break;
                    }
                    console.log(`[login] attempt=${loginAttempt} url=${page.url()} title=${await page.title().catch(()=>'')}`);
                    if (!page.url().includes('/auth/login')) { loggedIn = true; break; }
                    const errText = await page.evaluate(() => document.body ? document.body.innerText : '').catch(() => '');
                    if (/Incorrect password or no account|密码不正确|账号不存在/.test(errText)) {
                        console.error('   >> ❌ 登录失败: 账号或密码错误');
                        const shot = await debugSnapshot(page, 'login_bad_password', i, user.username);
                        await sendTelegramMessage(`❌ *登录失败*\n用户: ${maskEmail(user.username)}\n原因: 账号或密码错误`, shot);
                        break;
                    }
                    await debugSnapshot(page, `login_stuck_${loginAttempt}`, i, user.username);
                } catch (e) {
                    console.log(`[login] attempt=${loginAttempt} error:`, e.message);
                    await debugSnapshot(page, `login_error_${loginAttempt}`, i, user.username);
                }
            }
            if (!loggedIn) {
                console.log('[login] 未能登录, 跳过该账号');
                finishRecord();
                continue;
            }
            // Ensure we are on dashboard list page
            if (!page.url().includes('/dashboard')) {
                await page.goto('https://dashboard.katabump.com/dashboard').catch(() => {});
                await page.waitForTimeout(2000);
            }

            console.log('正在寻找 "See/查看" 链接...');
            try {
                await page.locator('a[href*="/servers/edit?id="]').or(page.getByRole('link', { name: /^(See|查看|View)$/ })).first().waitFor({ timeout: 15000 });
                // 从 "See" 所在的行/卡片里取服务器名候选 (启发式, 仅作候选; 详情页 h1 优先)
                try {
                    const rowText = await page.locator('a[href*="/servers/edit?id="]').or(page.getByRole('link', { name: /^(See|查看|View)$/ })).first().evaluate((el) => {
                        const row = el.closest('tr') || el.closest('li') || el.closest('div');
                        return row ? row.innerText : '';
                    }).catch(() => '');
                    if (rowText) {
                        const lines = rowText.split('\n').map((s) => s.trim()).filter(Boolean);
                        const skip = /^(see|renew|manage|online|offline|free|gratuit|start|stop|restart|查看|续期|续费|管理|在线|离线|免费|启动|停止|重启)$/i;
                        const cand = lines.find((l) => !skip.test(l) && l.length <= 64);
                        if (cand) record.name = cand;
                    }
                } catch (e) { /* 忽略, 名字可为空 */ }
                await page.waitForTimeout(1000);
                await page.locator('a[href*="/servers/edit?id="]').or(page.getByRole('link', { name: /^(See|查看|View)$/ })).first().click();
            } catch (e) {
                console.log('未找到 "See/查看" 按钮:', e.message);
                await debugSnapshot(page, 'see_not_found', i, user.username);
                // one retry via direct dashboard URL
                try {
                    await page.goto('https://dashboard.katabump.com/dashboard');
                    await page.waitForTimeout(3000);
                    await page.locator('a[href*="/servers/edit?id="]').first().waitFor({ timeout: 10000 });
                    await page.locator('a[href*="/servers/edit?id="]').first().click();
                    console.log('[see] direct-dashboard retry succeeded');
                } catch (e2) {
                    console.log('[see] retry also failed:', e2.message);
                    await debugSnapshot(page, 'see_retry_failed', i, user.username);
                    finishRecord();
                    continue;
                }
            }

            // --- 收集服务器信息 (详情页文本 -> expiry.json) ---
            try {
                await page.waitForTimeout(1500);
                const info = await extractServerInfo(page);
                if (info.name) record.name = info.name;
                if (info.expiry) record.expiry = info.expiry;
                if (info.online !== null && info.online !== undefined) record.online = info.online;
            } catch (e) { console.log('[expiry] 提取服务器信息失败:', e.message); }

            // --- Renew 逻辑 ---
            let renewSuccess = false;
            // 2. 一个扁平化的主循环：尝试 Renew 整个流程 (最多 20 次)
            for (let attempt = 1; attempt <= 20; attempt++) {
                let hasCaptchaError = false;

                // 1. 如果是重试 (attempt > 1)，说明之前失败了或者刚刷新完页面
                // 我们直接开始寻找 Renew 按钮
                console.log(`\n[尝试 ${attempt}/20] 正在寻找 Renew 按钮...`);

                const renewBtn = page.getByRole('button', { name: /^(Renew|续期|续费|延长)$/ }).first();
                try {
                    // 稍微等待一下，防止页面刚刷新还没渲染出来
                    await renewBtn.waitFor({ state: 'visible', timeout: 5000 });
                } catch (e) { }

                if (await renewBtn.isVisible()) {
                    await renewBtn.click();
                    console.log('Renew 按钮已点击。等待模态框...');

                    const modal = page.locator('#renew-modal');
                    try { await modal.waitFor({ state: 'visible', timeout: 5000 }); } catch (e) {
                        console.log('模态框未出现？重试中...');
                        continue;
                    }

                    // 准备点击模态框中的确认 Renew 按钮
                    const confirmBtn = modal.getByRole('button', { name: /Renew|续期|续费|延长/ });
                    try {
                        await confirmBtn.waitFor({ state: 'visible', timeout: 3000 });
                    } catch (e) { }

                    if (await confirmBtn.isVisible()) {
                        console.log('   >> 直接点击模态框中的 Renew 确认按钮...');
                        await confirmBtn.click();

                        try {
                            const startVerifyTime = Date.now();
                            while (Date.now() - startVerifyTime < 5000) {
                                // 检查 URL 或页面中的未到期提示 (如: You can't renew your server yet...)
                                const currentUrl = page.url();
                                const notTimeLoc = page.getByText(/can't renew your server yet|还不能续|无法续期|未到.*续期|暂无法续/);
                                const isNotTime = currentUrl.includes('renew-error') || await notTimeLoc.isVisible().catch(() => false);

                                if (isNotTime) {
                                    let dateStr = 'Unknown Date';

                                    // 1. 尝试从页面红色警告框获取文本
                                    try {
                                        if (await notTimeLoc.first().isVisible({ timeout: 1000 })) {
                                            const text = await notTimeLoc.first().innerText();
                                            const match = text.match(/as of\s+([^\(\n\r]+)/i);
                                            if (match) dateStr = match[1].trim();
                                        }
                                    } catch (e) { }

                                    // 2. 如果页面没提取到，从 URL 参数提取 (把 + 转为空格)
                                    if (dateStr === 'Unknown Date' && currentUrl.includes('renew-error')) {
                                        try {
                                            const rawUrlText = currentUrl.replace(/\+/g, ' ');
                                            const decodedUrl = decodeURIComponent(rawUrlText);
                                            const matchUrl = decodedUrl.match(/as of\s+([^\(\n\r&]+)/i);
                                            if (matchUrl) dateStr = matchUrl[1].trim();
                                        } catch (e) { }
                                    }

                                    console.log(`   >> ⏳ 暂无法续期。下次可用时间: ${dateStr}`);
                                    record.nextRenewable = normalizeDate(dateStr);
                                    record.lastResult = 'not_yet';

                                    // 截图证明
                                    const fs = require('fs');
                                    const path = require('path');
                                    const photoDir = path.join(process.cwd(), 'screenshots');
                                    if (!fs.existsSync(photoDir)) fs.mkdirSync(photoDir, { recursive: true });
                                    const safeUser = user.username.replace(/[^a-z0-9]/gi, '_');
                                    const skipShotPath = path.join(photoDir, `${safeUser}_skip.png`);
                                    try { await page.screenshot({ path: skipShotPath, fullPage: true }); } catch (e) { }

                                    await sendTelegramMessage(`⏳ *暂无法续期 (跳过)*\n用户: ${user.username}\n原因: 还没到时间\n下次可用: ${dateStr}`, skipShotPath);

                                    renewSuccess = true; // 标记完成，跳出重试
                                    try {
                                        const closeBtn = modal.getByRole('button', { name: /Close|关闭/ });
                                        if (await closeBtn.isVisible()) await closeBtn.click();
                                    } catch (e) { }
                                    break;
                                }

                                // 检查是否有验证码错误提示
                                if (await page.getByText(/complete the captcha|完成.*验证/).isVisible().catch(() => false)) {
                                    console.log('   >> ⚠️ 检测到错误: "Please complete the captcha". 需要进行 Turnstile 验证.');
                                    hasCaptchaError = true;
                                    break;
                                }

                                await page.waitForTimeout(300);
                            }
                        } catch (e) { }

                        if (renewSuccess) break; // 还没到时间，直接结束当前用户

                        if (hasCaptchaError) {
                            console.log('   >> 尝试通过 Turnstile CDP 绕过验证码...');
                            for (let findAttempt = 0; findAttempt < 10; findAttempt++) {
                                const ok = await attemptTurnstileCdp(page);
                                if (ok) {
                                    await page.waitForTimeout(3000);
                                    await confirmBtn.click();
                                    break;
                                }
                                await page.waitForTimeout(1000);
                            }
                            console.log('   >> 刷新页面重试...');
                            await page.reload();
                            await page.waitForTimeout(3000);
                            continue;
                        }

                        // F. 检查成功 (模态框消失)
                        await page.waitForTimeout(2000);
                        if (!await modal.isVisible()) {
                            console.log('   >> ✅ Modal closed. Renew successful!');

                            // 截图成功状态
                            const fs = require('fs');
                            const path = require('path');
                            const photoDir = path.join(process.cwd(), 'screenshots');
                            if (!fs.existsSync(photoDir)) fs.mkdirSync(photoDir, { recursive: true });
                            const safeUser = user.username.replace(/[^a-z0-9]/gi, '_');
                            const successShotPath = path.join(photoDir, `${safeUser}_success.png`);
                            try { await page.screenshot({ path: successShotPath, fullPage: true }); } catch (e) { }

                            await sendTelegramMessage(`✅ *续期成功*\n用户: ${user.username}\n状态: 服务器已成功续期！`, successShotPath);
                            renewSuccess = true;
                            record.lastResult = 'renewed';
                            // 续期成功后重新读取新的到期时间 (防御性读取: 读不到就记 null, 不中断流程)
                            try {
                                await page.waitForTimeout(2000);
                                await page.reload();
                                await page.waitForTimeout(2500);
                                const infoAfter = await extractServerInfo(page);
                                if (infoAfter.expiry) record.expiry = infoAfter.expiry;
                                if (infoAfter.name) record.name = infoAfter.name;
                                if (infoAfter.online !== null && infoAfter.online !== undefined) record.online = infoAfter.online;
                                if (!record.expiry) console.log('[expiry] 续期后未读到新的到期时间, 记为 null');
                            } catch (e) { console.log('[expiry] 续期后读取新到期时间失败:', e.message); }
                            break;
                        } else {
                            console.log('   >> 模态框仍打开但无错误？重试循环...');
                            await page.reload();
                            await page.waitForTimeout(3000);
                            continue;
                        }
                    } else {
                        console.log('   >> 未找到模态框内的验证按钮？刷新中...');
                        await page.reload();
                        await page.waitForTimeout(3000);
                        continue;
                    }

                } else {
                    console.log('未找到 Renew 按钮 (服务器可能已续期或页面加载错误)。');
                    break;
                }
            }
        } catch (err) {
            console.error(`Error processing user:`, err);
        }

        // Snapshot before handling next user
        // In GitHub Actions, we save to 'screenshots' dir
        const fs = require('fs');
        const path = require('path');
        const photoDir = path.join(process.cwd(), 'screenshots');
        if (!fs.existsSync(photoDir)) fs.mkdirSync(photoDir, { recursive: true });
        // 使用不包含账号信息的编号作为文件名 (避免公开 Artifact 暴露真实邮箱)
        const screenshotPath = path.join(photoDir, `user_${i + 1}.png`);
        try {
            await page.screenshot({ path: screenshotPath, fullPage: true });
            console.log(`截图已保存至: ${screenshotPath}`);
        } catch (e) {
            console.log('截图失败:', e.message);
        }

        finishRecord();
        console.log(`用户处理完成\n`);
    }

    // --- 写入 expiry.json (供服务器端机器人读取; 即使个别账号失败也照常写) ---
    try { writeExpiryJson(serverRecords); } catch (e) { console.error('[expiry] 写入 expiry.json 失败:', e.message); }

    console.log('完成。');
    await browser.close();
    process.exit(0);
})();
