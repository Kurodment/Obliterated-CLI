import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def request(endpoint, payload=None, studio=False):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    base="http://127.0.0.1:1234/v1/" if studio else "http://127.0.0.1:11434/api/"
    req = Request(base + endpoint, data=body,
                  headers={"Content-Type":"application/json"})
    try:
        with build_opener(ProxyHandler({}), LocalOnly()).open(req, timeout=240 if body else 4) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail=json.load(exc).get("error")
        except (ValueError, OSError):
            detail=None
        raise RuntimeError(detail or f"Ollama HTTP {exc.code}") from exc
    except (URLError, TimeoutError, ConnectionError) as exc:
        if studio:
            raise RuntimeError("LM Studio yerel sunucusu 1234 portunda yanıt vermedi.") from exc
        raise RuntimeError("Ollama yanıt vermedi. Başlat menüsünden Ollama’yı açıp /model yaz.") from exc

def installed():
    folder=Path.home()/".ollama/models/manifests"
    result=[]
    for file in folder.glob("**/*"):
        if not file.is_file():
            continue
        parts=file.relative_to(folder).parts
        if len(parts)<3:
            continue
        prefix=parts[:-1]
        if prefix[0]=="registry.ollama.ai":
            prefix=prefix[1:]
            if prefix and prefix[0]=="library":
                prefix=prefix[1:]
        result.append("/".join(prefix)+":"+parts[-1])
    return sorted(result)

def available():
    return [model["name"] for model in request("tags").get("models",[])
            if model.get("name") and not model.get("remote_host") and not model["name"].endswith((":cloud","-cloud"))]

def studio_models():
    return ["LM/"+m["id"] for m in request("models",studio=True).get("data",[]) if m.get("id")]

def chat(model,history,text,meter=None):
    if model.startswith("LM/"):
        messages=history[-6:]+[{"role":"user","content":text}]
        data=request("chat/completions",{"model":model[3:],"messages":messages,"stream":False},studio=True)
        answer=data["choices"][0]["message"]["content"].strip()
        if not answer:
            raise RuntimeError("LM Studio boş yanıt verdi.")
        usage=data.get("usage")
        if usage and meter:
            meter("LM Studio",{"input_tokens":usage.get("prompt_tokens",0),"output_tokens":usage.get("completion_tokens",0)})
        history[:]=messages+[{"role":"assistant","content":answer}]
        return answer
    if model not in available():
        raise RuntimeError("Seçili model yerel Ollama listesinde bulunamadı. /model ile seçim yap.")
    details=request("show",{"model":model})
    if details.get("remote_host") or details.get("remote_model"):
        raise RuntimeError("Bu model uzaktan çalışıyor. Yerel bir model seç.")
    current={"role":"user","content":text}
    messages=history[-6:]+[current]
    payload={"model":model,"messages":messages,"stream":False,"keep_alive":"3m",
             "options":{"num_ctx":4096}}
    if "thinking" in details.get("capabilities",[]):
        payload["think"]=False
    result=request("chat",payload)
    if meter and "eval_count" in result:
        meter("Ollama",{"input_tokens":result.get("prompt_eval_count",0),"output_tokens":result["eval_count"]})
    answer=result.get("message",{}).get("content","").strip()
    if not answer:
        raise RuntimeError(result.get("error") or "Model boş yanıt verdi.")
    history[:]=messages+[{"role":"assistant","content":answer}]
    return answer
