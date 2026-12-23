import os, sys, json, base64
import renew_sb
from seleniumbase import SB

PUB = '-----BEGIN PUBLIC KEY-----\nMIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAvf/phCzxn5uyrJ5eAZiN\n5DBNuiOqXigfEiRGKYHk1mnA4RnqKLRxsLgERM01skPK1Q5/pCeyJ7f33uV4CsIp\nD6nkrt9eX3Hbev/b0lXdOV/0oaajSkNjgB69CtKDxNn3ARC7m6zkq1q+lPva22mH\nxg5S6s0txAQPWRlL9LlC3rxlOzxt5QMH7EVtLD/3N3+i5UD+E5Dwwit5GgAorjqv\nO9QMlqMTynLs2XhDxsuZdBXOB8smYrx4+9Xl2e/zmrkOBmt6PMabbHm/hdI7XDXy\naJ2yoDs02HZ/xIsU++q1R0urg0wP+XPOb/Gil1NM7ybfZy2aUlPuOie/pTWpXnbf\nb6WKRCUWuMdWXZ9qLaymRWqJS82CSFKaiTAEchxPx9rpNK6sb9raCOLKnw8R6/R6\njc5SjHoilu6/23Ds8Q+JcygiGuyoUVS/h+Z8DbV1F5ueY7MbZRBB1fym7QsvPyx7\ngQTcT6Me/8/0gChfgzJJwY8Q72pkM+uoZ8Ax/abahN+vAgMBAAE=\n-----END PUBLIC KEY-----\n'

def js_fetch(sb, method, path, body=None):
    script = """
    const [method, path, body] = arguments;
    const xsrf = decodeURIComponent((document.cookie.match(/XSRF-TOKEN=([^;]+)/)||[])[1]||'');
    const res = await fetch(path, {method, credentials:'same-origin',
      headers:{'Accept':'application/json','Content-Type':'application/json','X-XSRF-TOKEN':xsrf,'X-Requested-With':'XMLHttpRequest'},
      body: body ? JSON.stringify(body) : undefined});
    return [res.status, await res.text()];
    """
    return sb.execute_async_script(script + "\nconst cb=arguments[arguments.length-1];", method, path, body) if False else _async(sb, method, path, body)

def _async(sb, method, path, body):
    # SeleniumBase execute_script with promise: use async wrapper via callback
    code = """
    var cb = arguments[arguments.length-1];
    var method=arguments[0], path=arguments[1], body=arguments[2];
    var m=document.cookie.match(/XSRF-TOKEN=([^;]+)/);
    var xsrf=m?decodeURIComponent(m[1]):'';
    fetch(path,{method:method,credentials:'same-origin',headers:{'Accept':'application/json','Content-Type':'application/json','X-XSRF-TOKEN':xsrf,'X-Requested-With':'XMLHttpRequest'},body:body?JSON.stringify(body):undefined})
      .then(async r=>cb([r.status, await r.text()]))
      .catch(e=>cb([0,String(e)]));
    """
    return sb.driver.execute_async_script(code, method, path, body)

def attempt(user):
    proxy = os.environ.get("PROXY_ADDR", "127.0.0.1:1080")
    kwargs = {"uc": True, "headless": False, "incognito": True, "window_size": "1280,720", "proxy": proxy}
    with SB(**kwargs) as sb:
        r = renew_sb.login(sb, user, 3)
        if r != True:
            return r
        sb.uc_open_with_reconnect(f"{renew_sb.BASE}/dashboard", reconnect_time=3)
        sb.wait_for_element("a[href*='/servers/edit?id=']", timeout=30)
        sb.click("a[href*='/servers/edit?id=']")
        sb.sleep(4)
        text = sb.get_text("body")
        if "hercinia-server2" not in text or "49d30ee9" not in text:
            print("[apikey] server mismatch, abort"); return False
        print("[apikey] on service2 edit page")
        # click Access server
        clicked = sb.execute_script("""
          var els=[...document.querySelectorAll('a,button')];
          var el=els.find(e=>/access server/i.test(e.innerText||''));
          if(el){el.scrollIntoView(); el.click(); return el.href||el.tagName;} return null;
        """)
        print("[apikey] access click:", clicked)
        sb.sleep(6)
        info = sb.execute_script("""
          return {
            handles: null,
            forms: [...document.forms].map(f=>[f.method,f.action,[...f.elements].map(e=>e.name+':'+e.type)]),
            buttons: [...document.querySelectorAll('button')].map(b=>b.innerText.trim().slice(0,40)),
            links: [...document.querySelectorAll('a')].map(a=>[a.innerText.trim().slice(0,40),a.href]).filter(x=>/control|panel|access|server/i.test(x[0]+x[1])),
            modals: [...document.querySelectorAll('.modal,.swal2-popup,[role=dialog]')].map(m=>m.className+'|'+(m.querySelector('h1,h2,h3,h4,.modal-title')?.innerText||'')),
            inputs: [...document.querySelectorAll('input')].map(i=>i.name+':'+i.type+':'+(i.value?'hasvalue':'empty'))
          };
        """)
        print("[apikey] page info:", json.dumps(info)[:2000])
        print("[apikey] handles:", len(sb.driver.window_handles))
        modal_inputs = sb.execute_script("""
          var out=[];
          document.querySelectorAll('input').forEach(i=>{
            var lab='';
            var wrap=i.closest('div');
            if(wrap){var l=wrap.querySelector('label'); if(l) lab=l.innerText.trim().slice(0,40);}
            out.push({name:i.name,type:i.type,placeholder:i.placeholder,label:lab,value:i.value});
          });
          return out;
        """)
        print("[apikey] inputs meta:", json.dumps([{k:v for k,v in x.items() if k!='value'} | {'hasvalue': bool(x['value'])} for x in modal_inputs])[:1500])
        modal_inputs = [x for x in modal_inputs if x['name'] != 'csrf']
        print("[apikey] non-csrf inputs:", json.dumps([{k:v for k,v in x.items() if k!='value'} | {'hasvalue': bool(x['value'])} for x in modal_inputs])[:1500])
        from cryptography.hazmat.primitives import serialization, hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        pub = serialization.load_pem_public_key(PUB.encode())
        aes_key = AESGCM.generate_key(256); nonce = os.urandom(12)
        ct_data = AESGCM(aes_key).encrypt(nonce, json.dumps(modal_inputs).encode(), None)
        ct_key = pub.encrypt(aes_key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        blob = json.dumps({'k': base64.b64encode(ct_key).decode(), 'n': base64.b64encode(nonce).decode(), 'd': base64.b64encode(ct_data).decode()})
        with open("panel.enc.b64","w") as f: f.write(blob)
        print("[apikey] panel inputs encrypted")
        go = sb.execute_script("""
          var els=[...document.querySelectorAll('a,button')];
          var el=els.find(e=>/go to server/i.test(e.innerText||''));
          if(el){el.scrollIntoView(); el.click(); return el.href||el.tagName;} return null;
        """)
        print("[apikey] go click:", go)
        sb.sleep(8)
        print("[apikey] handles2:", len(sb.driver.window_handles))
        # switch to newest tab if opened
        handles = sb.driver.window_handles
        if len(handles) > 1:
            sb.driver.switch_to.window(handles[-1]); sb.sleep(4)
        print("[apikey] url:", sb.get_current_url())
        if "control.katabump.com" not in sb.get_current_url():
            # maybe link href direct
            href = sb.execute_script("var a=[...document.querySelectorAll('a')].find(e=>/access server/i.test(e.innerText||'')); return a?a.href:null;")
            print("[apikey] access href:", href)
            if href:
                sb.uc_open_with_reconnect(href, reconnect_time=3); sb.sleep(5)
                print("[apikey] url2:", sb.get_current_url())
        if "control.katabump.com" not in sb.get_current_url():
            print("[apikey] not on control panel"); return False
        status, body = _async(sb, "GET", "/api/client/account/api-keys", None)
        print("[apikey] list status", status)
        if status != 200:
            print(body[:300]); return False
        data = json.loads(body).get("data", [])
        for k in data:
            print("[apikey] existing:", k["attributes"].get("description"))
        for k in data:
            if k["attributes"].get("description") == "Yume2":
                ident = k["attributes"]["identifier"]
                s2, b2 = _async(sb, "DELETE", f"/api/client/account/api-keys/{ident}", None)
                print("[apikey] delete Yume2 status", s2)
        s3, b3 = _async(sb, "POST", "/api/client/account/api-keys", {"description": "Yume2", "allowed_ips": []})
        print("[apikey] create status", s3)
        if s3 not in (200, 201):
            print(b3[:300]); return False
        attrs = json.loads(b3)["attributes"]
        secret = attrs.get("secret_token") or ""
        print("[apikey] created prefix", secret[:13], "len", len(secret))
        if not secret:
            print("[apikey] no secret_token in response keys:", list(attrs.keys())); return False
        from cryptography.hazmat.primitives import serialization, hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        pub = serialization.load_pem_public_key(PUB.encode())
        ct = pub.encrypt(secret.encode(), padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        with open("apikey.enc.b64", "w") as f:
            f.write(base64.b64encode(ct).decode())
        print("[apikey] encrypted key written")
        return True

def main():
    users = renew_sb.load_users()
    for u in users:
        if u.get("username"): print(f"::add-mask::{u['username']}")
        if u.get("password"): print(f"::add-mask::{u['password']}")
    if len(users) < 3:
        print("users <3"); return 1
    user = users[2]
    renew_sb._init_node_tracking()
    for i in range(1, 5):
        print(f"[apikey] attempt {i}")
        try:
            r = attempt(user)
        except Exception as e:
            print("[apikey] error", type(e).__name__, e); r = False
        if r is True:
            return 0
        if r == "captcha" and i < 4:
            if renew_sb._SELECTED_HASH and renew_sb._SELECTED_HASH not in renew_sb._FAILED_HASHES:
                renew_sb._FAILED_HASHES.append(renew_sb._SELECTED_HASH)
            if not renew_sb.rotate_node():
                break
            continue
        break
    return 1

if __name__ == "__main__":
    sys.exit(main())
