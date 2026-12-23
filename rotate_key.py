import base64, json, os, re, subprocess, sys, urllib.request, urllib.error, http.cookiejar
import renew_sb as R
PUB=open("pubkey.pem").read()
def enc(s):
    open("/tmp/pub.pem","w").write(PUB)
    p=subprocess.run(["openssl","pkeyutl","-encrypt","-pubin","-inkey","/tmp/pub.pem","-pkeyopt","rsa_padding_mode:oaep","-pkeyopt","rsa_oaep_md:sha256"],input=s.encode(),capture_output=True,check=True)
    return base64.b64encode(p.stdout).decode()
def panel(u,pw,proxy):
    cj=http.cookiejar.CookieJar(); hs=[urllib.request.HTTPCookieProcessor(cj)]
    if proxy: hs.append(urllib.request.ProxyHandler({"http":f"http://{proxy}","https":f"http://{proxy}"}))
    op=urllib.request.build_opener(*hs)
    def req(m,url,data=None,csrf=None):
        h={"User-Agent":"Mozilla/5.0","Accept":"application/json"}; b=None
        if data is not None: b=json.dumps(data).encode(); h["Content-Type"]="application/json"
        if csrf: h["X-CSRF-TOKEN"]=csrf
        r=urllib.request.Request(url,data=b,headers=h,method=m)
        try:
            with op.open(r,timeout=30) as x: return x.status,x.read().decode(errors="ignore")
        except urllib.error.HTTPError as e: return e.code,e.read().decode(errors="ignore")
    st,html=req("GET","https://control.katabump.com/auth/login")
    m=re.search(r'name="csrf-token" content="([^"]+)"',html); csrf=m.group(1) if m else None
    print(f"[panel] page {st} csrf={bool(csrf)} recaptcha={'recaptcha' in html.lower()}")
    st,body=req("POST","https://control.katabump.com/auth/login",{"user":u,"password":pw},csrf)
    print(f"[panel] login {st} {body[:200]}")
    if st not in (200,204): return None,None,req
    st,html=req("GET","https://control.katabump.com/")
    m=re.search(r'name="csrf-token" content="([^"]+)"',html)
    if m: csrf=m.group(1)
    print(f"[panel] home {st}")
    return op,csrf,req
def main():
    users=R.load_users()
    for u in users:
        if u.get("username"): print(f"::add-mask::{u['username']}")
        if u.get("password"): print(f"::add-mask::{u['password']}")
    cand=[u for u in users if "forliion.com" in (u.get("username") or "")]
    print(f"[users] total={len(users)} cand={len(cand)}")
    if not cand: return 2
    proxy="127.0.0.1:1080" if (os.environ.get("NODE_LINK") or os.environ.get("SUB_URL")) else None
    R._init_node_tracking()
    from seleniumbase import SB
    creds=None
    for attempt in range(1,4):
        try:
            kw={"uc":True,"headless":False,"incognito":True,"window_size":"1280,720"}
            if proxy: kw["proxy"]=proxy
            with SB(**kw) as sb:
                res=R.login(sb,cand[0],99)
                if res=="captcha":
                    print("[dash] captcha rotate")
                    if attempt<3 and R.rotate_node(): continue
                    return 3
                if not res: return 4
                sb.uc_open_with_reconnect(f"{R.BASE}/dashboard",reconnect_time=3)
                sb.wait_for_element("a[href*='/servers/edit?id=']",timeout=30)
                sb.click("a[href*='/servers/edit?id=']"); sb.sleep(3)
                print(f"[dash] edit {sb.get_current_url()}")
                clicked=sb.execute_script("const t=[...document.querySelectorAll('button,a')].find(e=>/access server/i.test(e.innerText||''));if(t){t.click();return t.innerText.trim().slice(0,60);}return null;")
                print(f"[dash] access {clicked}"); sb.sleep(2)
                info=sb.execute_script("return {inputs:[...document.querySelectorAll('input')].map(i=>({type:i.type,name:i.name,id:i.id,ph:i.placeholder,len:(i.value||'').length})),links:[...document.querySelectorAll('a')].map(a=>({t:(a.innerText||'').trim().slice(0,40),href:a.href})).filter(x=>/control|server/i.test(x.href+x.t))};")
                print(f"[dash] modal {json.dumps(info)[:1500]}")
                vals=sb.execute_script("return [...document.querySelectorAll('input')].filter(i=>i.value).map(i=>({type:i.type,name:i.name,id:i.id,value:i.value}));") or []
                for v in vals: print(f"::add-mask::{v['value']}")
                print(f"[dash] filled {[(v['type'],v['name'],v['id'],len(v['value'])) for v in vals]}")
                labels=sb.execute_script("return [...document.querySelectorAll('input')].filter(i=>i.value&&i.type!='hidden').map(i=>{let e=i;for(let k=0;k<4&&e.parentElement;k++)e=e.parentElement;let t=(e.innerText||'').replace(i.value,'<v>').slice(0,160);return {name:i.name,type:i.type,len:i.value.length,ctx:t};});")
                print(f"[dash] labels {json.dumps(labels)[:2000]}")
                pw=next((v['value'] for v in vals if v['name']=='actual-passwd'),None)
                others=[v['value'] for v in vals if v['type']=='text' and v['name'] not in ('actual-passwd','name')]
                if pw: creds=(others[-1] if others else None,pw)
                break
        except Exception as e:
            print(f"[dash] attempt {attempt} {type(e).__name__}: {e}")
            if attempt==3: return 5
    if not creds or not creds[1]: print("no panel pw"); return 6
    if not creds[0]: print("no panel user"); return 7
    op,csrf,req=panel(creds[0],creds[1],proxy)
    if not op: return 8
    st,body=req("GET","https://control.katabump.com/api/client/account/api-keys",None,csrf)
    print(f"[keys] list {st} {body[:600]}")
    if st!=200: return 9
    for k in json.loads(body).get("data",[]):
        a=k.get("attributes",{}); print(f"[keys] {a.get('identifier')} {a.get('description')}")
        if a.get("description")=="Yume2":
            st2,_=req("DELETE",f"https://control.katabump.com/api/client/account/api-keys/{a['identifier']}",None,csrf)
            print(f"[keys] delete Yume2 {st2}")
    st,body=req("POST","https://control.katabump.com/api/client/account/api-keys",{"description":"Yume","allowed_ips":[]},csrf)
    print(f"[keys] create {st}")
    if st not in (200,201): print(body[:500]); return 10
    d=json.loads(body); secret=(d.get("meta") or {}).get("secret_token") or ""
    print(f"[keys] new {(d.get('attributes') or {}).get('identifier')} len={len(secret)} prefix={secret[:13]}")
    if not secret: return 11
    print(f"::add-mask::{secret}")
    print("ENCRYPTED_KEY_B64="+enc(secret))
    def api(m,url,data=None):
        h={"Authorization":f"Bearer {secret}","Accept":"application/json","Content-Type":"application/json","User-Agent":"curl/8.5.0"}
        r=urllib.request.Request(url,data=json.dumps(data).encode() if data is not None else None,headers=h,method=m)
        try:
            with urllib.request.urlopen(r,timeout=30) as x: return x.status,x.read().decode(errors="ignore")
        except urllib.error.HTTPError as e: return e.code,e.read().decode(errors="ignore")
    st,body=api("GET","https://control.katabump.com/api/client"); print(f"[api] list {st}")
    servers=[(x["attributes"]["name"],x["attributes"]["identifier"]) for x in json.loads(body).get("data",[])] if st==200 else []
    print(f"[api] servers={servers}")
    target=next((i for n,i in servers if n=="hercinia-server2"),"49d30ee9")
    st,body=api("POST",f"https://control.katabump.com/api/client/servers/{target}/power",{"signal":"restart"})
    print(f"[api] restart {target} {st}")
    return 0 if st in (200,204) else 12
if __name__=="__main__": sys.exit(main())
