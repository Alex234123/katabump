import base64, json, os, subprocess, sys, urllib.request, urllib.error
import renew_sb as R
PUB=open("pubkey.pem").read()
def enc(s):
    open("/tmp/pub.pem","w").write(PUB)
    p=subprocess.run(["openssl","pkeyutl","-encrypt","-pubin","-inkey","/tmp/pub.pem","-pkeyopt","rsa_padding_mode:oaep","-pkeyopt","rsa_oaep_md:sha256"],input=s.encode(),capture_output=True,check=True)
    return base64.b64encode(p.stdout).decode()
JS_KEYS = """
const cb=arguments[arguments.length-1];
const csrf=document.querySelector('meta[name=csrf-token]')?.content||'';
const H={'Accept':'application/json','Content-Type':'application/json','X-CSRF-TOKEN':csrf};
(async()=>{
  try{
    let r=await fetch('/api/client/account/api-keys',{headers:H});
    let lb=await r.text(); let keys=[]; try{keys=JSON.parse(lb).data||[]}catch(e){}
    let del=[], descs=keys.map(k=>k.attributes.description);
    for(const k of keys){ if(k.attributes.description=='Yume2'){ let d=await fetch('/api/client/account/api-keys/'+k.attributes.identifier,{method:'DELETE',headers:H}); del.push(d.status);} }
    let c=await fetch('/api/client/account/api-keys',{method:'POST',headers:H,body:JSON.stringify({description:'Yume',allowed_ips:[]})});
    cb({listStatus:r.status,descs,del,createStatus:c.status,createBody:await c.text()});
  }catch(e){cb({error:String(e)})}
})();
"""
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
    secret=None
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
                clicked=sb.execute_script("const t=[...document.querySelectorAll('button,a')].find(e=>/access server/i.test(e.innerText||''));if(t){t.click();return 1;}return 0;")
                print(f"[dash] access clicked={clicked}"); sb.sleep(2)
                vals=sb.execute_script("return [...document.querySelectorAll('input')].filter(i=>i.value).map(i=>({type:i.type,name:i.name,value:i.value}));") or []
                for v in vals: print(f"::add-mask::{v['value']}")
                pw=next((v['value'] for v in vals if v['name']=='actual-passwd'),None)
                texts=[v['value'] for v in vals if v['type']=='text' and v['name']=='']
                link=next((t for t in texts if t.startswith('http')),None)
                ident=next((t for t in texts if not t.startswith('http') and len(t)>8),None)
                print(f"[dash] pw={bool(pw)} link={bool(link)} ident_len={len(ident) if ident else 0}")
                txt=sb.get_text('body')
                import re as _re; txt=_re.sub(r'[\w.+-]+@[\w-]+\.[\w.]+','<email>',txt)
                print('[dash] body', txt[:2000].replace(chr(10),' | '))
                if not (pw and link and ident): return 6
                # inspect Change password tab
                cp=sb.execute_script("const t=[...document.querySelectorAll('button,a')].find(e=>/change password/i.test(e.innerText||''));if(t){t.click();return 1;}return 0;")
                sb.sleep(2)
                print(f"[dash] change-pw clicked {cp} body", sb.get_text('body')[:1200].replace(chr(10),' | '))
                print("[dash] cp inputs", sb.execute_script("return [...document.querySelectorAll('input')].filter(i=>i.type!='hidden').map(i=>({type:i.type,name:i.name,id:i.id,ph:i.placeholder,len:(i.value||'').length}));"))
                # reset panel password via dashboard (actual-passwd appears stale)
                import secrets as _sec, string as _str
                newpw=''.join(_sec.choice(_str.ascii_letters+_str.digits) for _ in range(15))+'!'
                print(f"::add-mask::{newpw}")
                sb.type("#newPassword", newpw)
                sb.execute_script("const c=document.querySelector('#newPassword').closest('form')?.querySelector('input[type=checkbox]'); if(c) c.click();")
                sb.sleep(4)
                print("[dash] scripts", sb.execute_script("return [...document.querySelectorAll('script')].map(x=>x.src||(x.textContent.includes('change-passwd')?x.textContent.slice(0,4000):x.textContent.slice(0,80))).join(' | ').slice(0,3000);"))
                print("[dash] form html", sb.execute_script("const f=document.querySelector('#newPassword').closest('form');return f.outerHTML.replace(/value=\"[^\"]*\"/g,'value=<v>').slice(0,2500);"))
                print("[dash] form info", sb.execute_script("const f=document.querySelector('#newPassword').closest('form');return JSON.stringify({action:f.action,method:f.method,inputs:[...f.querySelectorAll('input')].map(i=>({type:i.type,name:i.name,id:i.id,checked:i.checked,len:(i.value||'').length})),buttons:[...f.querySelectorAll('button')].map(b=>b.innerText.trim())});"))
                sb.execute_script("const b=[...document.querySelectorAll('button')].find(e=>e.innerText.trim()=='Change password'); if(b) b.click();")
                sb.sleep(6)
                print('[dash] alerts', sb.execute_script("return [...document.querySelectorAll('.alert')].map(a=>a.innerText).join(' | ');"))
                sb.refresh(); sb.sleep(3)
                print('[dash] actual-passwd len after', sb.execute_script("const i=document.querySelector('input[name=actual-passwd]');return i?i.value.length:0;"))
                pw=newpw
                # back to Access server
                sb.execute_script("const t=[...document.querySelectorAll('button,a')].find(e=>/access server/i.test(e.innerText||''));if(t)t.click();")
                sb.sleep(2)
                # click Go to server in modal (may auto-login via form POST)
                clicked2=sb.execute_script("const t=[...document.querySelectorAll('button,a,input[type=submit]')].find(e=>/go to server/i.test(e.innerText||e.value||''));if(t){t.click();return t.tagName;}return null;")
                print(f"[dash] go clicked {clicked2}")
                sb.sleep(6)
                try: sb.switch_to_newest_tab()
                except Exception as e: print(f"[dash] tab {type(e).__name__}")
                print(f"[panel] after go {sb.get_current_url()}")
                if '/auth/login' in sb.get_current_url():
                    # fetch login candidates incl name variants
                    JS_LOGIN = """
                    const cb=arguments[arguments.length-1]; const cand=window.__cand; const pw=window.__pw;
                    const csrf=document.querySelector('meta[name=csrf-token]')?.content||'';
                    (async()=>{ let out=[];
                      for(const u of cand){
                        try{ let r=await fetch('/auth/login',{method:'POST',headers:{'Accept':'application/json','Content-Type':'application/json','X-CSRF-TOKEN':csrf},body:JSON.stringify({user:u,password:pw})});
                        out.push({u_len:u.length,status:r.status,body:(await r.text()).slice(0,200)}); if(r.status==200||r.status==204) break;
                        }catch(e){out.push({error:String(e)})}
                      } cb(out); })();
                    """
                    usernames=[ident, cand[0].get('username',''), ident+'.49d30ee9', 'hercinia-server2']
                    sb.execute_script('window.__cand='+json.dumps(usernames)+';window.__pw='+json.dumps(pw)+';')
                    out=sb.execute_async_script(JS_LOGIN)
                    print(f"[panel] fetch login {out}")
                    sb.open(link); sb.sleep(4)
                    print(f"[panel] after login {sb.get_current_url()}")
                    if '/auth/login' in sb.get_current_url():
                        print("[panel] login failed"); return 7
                out=sb.execute_async_script(JS_KEYS)
                print(f"[keys] list {out.get('listStatus')} descs={out.get('descs')} del={out.get('del')} create {out.get('createStatus')} err={out.get('error')}")
                if out.get('createStatus') not in (200,201):
                    print(str(out.get('createBody'))[:500]); return 8
                d=json.loads(out['createBody']); secret=(d.get('meta') or {}).get('secret_token') or ''
                print(f"[keys] new {(d.get('attributes') or {}).get('identifier')} len={len(secret)} prefix={secret[:13]}")
                if not secret: return 9
                print(f"::add-mask::{secret}")
                print("ENCRYPTED_KEY_B64="+enc(secret))
                break
        except Exception as e:
            print(f"[attempt {attempt}] {type(e).__name__}: {e}")
            if attempt==3: return 5
    if not secret: return 10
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
