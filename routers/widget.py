"""
Widget endpoint — serves the embeddable try-on widget JS and CSS.
Fashion websites add one script tag and get the full try-on experience.
"""
from fastapi import APIRouter, Request
from fastapi.responses import Response

router = APIRouter(tags=["Widget"])


WIDGET_CSS = """
:root{--vton-primary:#6366f1;--vton-bg:#0f0f13;--vton-surface:#1a1a24;--vton-border:#2a2a3a;--vton-text:#f0f0f0;--vton-muted:#888}
#vton-fab{position:fixed;bottom:28px;right:28px;z-index:999999;background:var(--vton-primary);color:#fff;border:none;border-radius:50px;padding:14px 22px;font-size:15px;font-weight:600;cursor:pointer;box-shadow:0 4px 24px rgba(99,102,241,.5);display:flex;align-items:center;gap:8px;font-family:system-ui,sans-serif;transition:transform .2s,box-shadow .2s}
#vton-fab:hover{transform:translateY(-2px);box-shadow:0 8px 32px rgba(99,102,241,.7)}
#vton-overlay{display:none;position:fixed;inset:0;z-index:9999999;background:rgba(0,0,0,.75);backdrop-filter:blur(6px);align-items:center;justify-content:center;font-family:system-ui,sans-serif}
#vton-overlay.vton-open{display:flex}
#vton-modal{background:var(--vton-bg);border:1px solid var(--vton-border);border-radius:20px;width:min(560px,95vw);max-height:92vh;overflow-y:auto;padding:32px;position:relative;color:var(--vton-text)}
#vton-modal h2{margin:0 0 6px;font-size:22px;font-weight:700}
#vton-modal p.vton-sub{margin:0 0 24px;font-size:13px;color:var(--vton-muted)}
#vton-close{position:absolute;top:16px;right:16px;background:none;border:none;color:var(--vton-muted);font-size:22px;cursor:pointer;line-height:1}
#vton-close:hover{color:var(--vton-text)}
.vton-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:20px}
.vton-drop{border:2px dashed var(--vton-border);border-radius:12px;min-height:160px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;cursor:pointer;transition:border-color .2s,background .2s;position:relative;overflow:hidden;background:var(--vton-surface)}
.vton-drop:hover,.vton-drop.vton-dragover{border-color:var(--vton-primary);background:rgba(99,102,241,.08)}
.vton-drop img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;border-radius:10px}
.vton-drop span{font-size:12px;color:var(--vton-muted);text-align:center;padding:8px;position:relative}
.vton-drop-icon{font-size:28px;position:relative}
.vton-label{font-size:12px;font-weight:600;color:var(--vton-muted);text-transform:uppercase;letter-spacing:.05em;margin-bottom:6px}
.vton-btn{width:100%;padding:14px;background:var(--vton-primary);color:#fff;border:none;border-radius:12px;font-size:15px;font-weight:600;cursor:pointer;transition:opacity .2s}
.vton-btn:disabled{opacity:.5;cursor:not-allowed}
.vton-btn:hover:not(:disabled){opacity:.9}
.vton-status{text-align:center;font-size:13px;color:var(--vton-muted);margin:12px 0 0}
.vton-result{margin-top:20px;border-radius:12px;overflow:hidden;display:none}
.vton-result img{width:100%;border-radius:12px;display:block}
.vton-result-actions{display:flex;gap:10px;margin-top:12px}
.vton-result-actions a,.vton-result-actions button{flex:1;padding:10px;border-radius:8px;font-size:13px;font-weight:600;text-align:center;cursor:pointer;text-decoration:none}
.vton-dl{background:var(--vton-primary);color:#fff;border:none}
.vton-retry{background:var(--vton-surface);color:var(--vton-text);border:1px solid var(--vton-border)}
.vton-auth{margin-bottom:20px}
.vton-auth input{width:100%;padding:10px 14px;background:var(--vton-surface);border:1px solid var(--vton-border);border-radius:8px;color:var(--vton-text);font-size:14px;margin-bottom:10px;box-sizing:border-box;outline:none}
.vton-auth input:focus{border-color:var(--vton-primary)}
.vton-err{color:#f87171;font-size:13px;margin:8px 0;text-align:center}
.vton-spinner{display:inline-block;width:18px;height:18px;border:2px solid #fff4;border-top-color:#fff;border-radius:50%;animation:vton-spin .7s linear infinite;vertical-align:middle;margin-right:8px}
@keyframes vton-spin{to{transform:rotate(360deg)}}
"""

WIDGET_JS = r"""
(function(){
  var cfg = (document.currentScript || {}).dataset || {};
  var API = (cfg.api || "").replace(/\/$/, "") || window.VTON_API || "";
  var TOKEN_KEY = "vton_token";

  // ── inject CSS ──────────────────────────────────────────────────────────────
  var style = document.createElement("style");
  style.textContent = WIDGET_CSS_PLACEHOLDER;
  document.head.appendChild(style);

  // ── build DOM ───────────────────────────────────────────────────────────────
  var fab = document.createElement("button");
  fab.id = "vton-fab";
  fab.innerHTML = '<span>👗</span> Virtual Try-On';
  document.body.appendChild(fab);

  var overlay = document.createElement("div");
  overlay.id = "vton-overlay";
  overlay.innerHTML = `
  <div id="vton-modal">
    <button id="vton-close" title="Close">✕</button>
    <h2>Virtual Try-On</h2>
    <p class="vton-sub">Upload a person photo and a garment — AI will dress them up.</p>

    <div id="vton-auth-section" class="vton-auth" style="display:none">
      <input id="vton-email" type="email" placeholder="Email" />
      <input id="vton-pass" type="password" placeholder="Password" />
      <div id="vton-auth-err" class="vton-err"></div>
      <button class="vton-btn" id="vton-login-btn">Sign In</button>
      <div class="vton-status" style="margin-top:10px">
        No account? <a href="#" id="vton-reg-link" style="color:var(--vton-primary)">Register</a>
      </div>
    </div>

    <div id="vton-main" style="display:none">
      <div class="vton-grid">
        <div>
          <div class="vton-label">Person Photo</div>
          <div class="vton-drop" id="vton-person-drop">
            <span class="vton-drop-icon">🧍</span>
            <span>Click or drop photo</span>
          </div>
          <input type="file" id="vton-person-file" accept="image/*" style="display:none">
        </div>
        <div>
          <div class="vton-label">Garment</div>
          <div class="vton-drop" id="vton-garment-drop">
            <span class="vton-drop-icon">👕</span>
            <span>Click or drop garment</span>
          </div>
          <input type="file" id="vton-garment-file" accept="image/*" style="display:none">
        </div>
      </div>
      <button class="vton-btn" id="vton-gen-btn" disabled>Generate Try-On</button>
      <div class="vton-status" id="vton-status"></div>
      <div class="vton-result" id="vton-result">
        <img id="vton-result-img" src="" alt="Try-On Result">
        <div class="vton-result-actions">
          <a class="vton-dl" id="vton-dl-btn" download="tryon_result.png">⬇ Download</a>
          <button class="vton-retry" id="vton-retry-btn">↩ Try Again</button>
        </div>
      </div>
    </div>
  </div>`;
  document.body.appendChild(overlay);

  // ── helpers ──────────────────────────────────────────────────────────────────
  function $(id){ return document.getElementById(id); }
  function storedToken(){ return localStorage.getItem(TOKEN_KEY); }
  function saveToken(t){ localStorage.setItem(TOKEN_KEY, t); }
  function clearToken(){ localStorage.removeItem(TOKEN_KEY); }

  function setStatus(msg, spin){
    $("vton-status").innerHTML = spin
      ? '<span class="vton-spinner"></span>' + msg
      : msg;
  }

  function setupDrop(dropId, fileId, onFile){
    var drop = $(dropId), file = $(fileId);
    drop.addEventListener("click", function(){ file.click(); });
    file.addEventListener("change", function(){ if(file.files[0]) onFile(file.files[0]); });
    drop.addEventListener("dragover", function(e){ e.preventDefault(); drop.classList.add("vton-dragover"); });
    drop.addEventListener("dragleave", function(){ drop.classList.remove("vton-dragover"); });
    drop.addEventListener("drop", function(e){
      e.preventDefault(); drop.classList.remove("vton-dragover");
      if(e.dataTransfer.files[0]) onFile(e.dataTransfer.files[0]);
    });
  }

  function previewDrop(dropId, file){
    var drop = $(dropId);
    var reader = new FileReader();
    reader.onload = function(e){
      drop.innerHTML = '<img src="' + e.target.result + '" alt="preview">';
    };
    reader.readAsDataURL(file);
  }

  function showModal(){ overlay.classList.add("vton-open"); }
  function hideModal(){ overlay.classList.remove("vton-open"); }

  function showSection(which){
    $("vton-auth-section").style.display = which === "auth" ? "" : "none";
    $("vton-main").style.display = which === "main" ? "" : "none";
  }

  // ── state ────────────────────────────────────────────────────────────────────
  var personFile = null, garmentFile = null;

  function updateBtn(){
    $("vton-gen-btn").disabled = !(personFile && garmentFile);
  }

  setupDrop("vton-person-drop","vton-person-file",function(f){
    personFile = f; previewDrop("vton-person-drop", f); updateBtn();
  });
  setupDrop("vton-garment-drop","vton-garment-file",function(f){
    garmentFile = f; previewDrop("vton-garment-drop", f); updateBtn();
  });

  // ── open / close ─────────────────────────────────────────────────────────────
  fab.addEventListener("click", function(){
    showModal();
    if(storedToken()) showSection("main");
    else showSection("auth");
  });
  $("vton-close").addEventListener("click", hideModal);
  overlay.addEventListener("click", function(e){ if(e.target === overlay) hideModal(); });

  // ── auth ─────────────────────────────────────────────────────────────────────
  async function doLogin(){
    var email = $("vton-email").value.trim();
    var pass = $("vton-pass").value;
    $("vton-auth-err").textContent = "";
    if(!email || !pass){ $("vton-auth-err").textContent = "Please fill in all fields."; return; }
    $("vton-login-btn").disabled = true;
    $("vton-login-btn").innerHTML = '<span class="vton-spinner"></span>Signing in...';
    try{
      var r = await fetch(API + "/api/auth/login", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({email, password: pass})
      });
      var d = await r.json();
      if(!r.ok) throw new Error(d.detail || "Login failed");
      saveToken(d.access_token);
      showSection("main");
    } catch(e){
      $("vton-auth-err").textContent = e.message;
    } finally{
      $("vton-login-btn").disabled = false;
      $("vton-login-btn").textContent = "Sign In";
    }
  }

  $("vton-login-btn").addEventListener("click", doLogin);
  $("vton-reg-link").addEventListener("click", function(e){
    e.preventDefault();
    window.open(API.replace("63735","63967") + "/register", "_blank");
  });

  // ── generate ─────────────────────────────────────────────────────────────────
  async function generate(){
    var token = storedToken();
    if(!token){ showSection("auth"); return; }

    $("vton-gen-btn").disabled = true;
    $("vton-result").style.display = "none";
    setStatus("Uploading images…", true);

    var form = new FormData();
    form.append("human_image", personFile);
    form.append("garment_image", garmentFile);

    try{
      // Submit job
      var r = await fetch(API + "/api/tryon", {
        method:"POST", headers:{"Authorization":"Bearer " + token}, body: form
      });
      if(r.status === 401){ clearToken(); showSection("auth"); return; }
      var d = await r.json();
      if(!r.ok) throw new Error(d.detail || "Submission failed");

      var jobId = d.job_id;
      setStatus("Generating… this takes ~30 seconds", true);

      // Poll
      for(var i = 0; i < 180; i++){
        await new Promise(res => setTimeout(res, 3000));
        var pr = await fetch(API + "/api/jobs/" + jobId, {
          headers:{"Authorization":"Bearer " + token}
        });
        var pd = await pr.json();

        if(pd.status === "success"){
          var imgSrc = pd.generated_images[0];
          $("vton-result-img").src = imgSrc;
          $("vton-dl-btn").href = imgSrc;
          $("vton-result").style.display = "block";
          setStatus("✅ Done in " + pd.processing_time.toFixed(1) + "s", false);

          // Fire custom event so the host website can react
          window.dispatchEvent(new CustomEvent("vton:result", { detail: { imageDataUri: imgSrc, jobId } }));
          return;
        }
        if(pd.status === "failure"){
          throw new Error(pd.error || "Generation failed");
        }
      }
      throw new Error("Timed out waiting for result");

    } catch(e){
      setStatus("❌ " + e.message, false);
    } finally{
      $("vton-gen-btn").disabled = false;
    }
  }

  $("vton-gen-btn").addEventListener("click", generate);

  // ── retry  ───────────────────────────────────────────────────────────────────
  $("vton-retry-btn").addEventListener("click", function(){
    $("vton-result").style.display = "none";
    $("vton-person-drop").innerHTML = '<span class="vton-drop-icon">🧍</span><span>Click or drop photo</span>';
    $("vton-garment-drop").innerHTML = '<span class="vton-drop-icon">👕</span><span>Click or drop garment</span>';
    personFile = null; garmentFile = null; updateBtn();
    setStatus("", false);
  });

  // ── allow host site to trigger via JS ───────────────────────────────────────
  window.VTryOn = {
    open: showModal,
    close: hideModal,
    setPersonImage: function(file){ personFile = file; previewDrop("vton-person-drop", file); updateBtn(); },
    setGarmentImage: function(file){ garmentFile = file; previewDrop("vton-garment-drop", file); updateBtn(); },
  };

})();
"""

@router.get("/widget.js")
async def serve_widget_js(request: Request):
    """
    Embeddable virtual try-on widget.
    Add to any fashion website:
      <script src="http://YOUR_API_HOST/widget.js" data-api="http://YOUR_API_HOST"></script>
    """
    api_base = str(request.base_url).rstrip("/")
    js = WIDGET_JS.replace("WIDGET_CSS_PLACEHOLDER", repr(WIDGET_CSS))
    return Response(content=js, media_type="application/javascript",
                    headers={"Access-Control-Allow-Origin": "*",
                             "Cache-Control": "public, max-age=300"})
