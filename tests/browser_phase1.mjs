// Run against a disposable local CriderCloud instance and an isolated Chromium profile.
import assert from "node:assert/strict";
import {setTimeout as sleep} from "node:timers/promises";
const base = process.env.CRIDER_TEST_URL;
const debug = process.env.CRIDER_CHROMIUM_URL;
const response = await fetch(debug + "/json/new?" + encodeURIComponent(base), {method:"PUT"});
const {webSocketDebuggerUrl} = await response.json();
const socket = new WebSocket(webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, {once:true});
  socket.addEventListener("error", reject, {once:true});
});
let seq = 0;
const pending = new Map();
socket.addEventListener("message", event => {
  const {id, result, error} = JSON.parse(event.data);
  if (!pending.has(id)) return;
  const {resolve,reject,timer} = pending.get(id);
  pending.delete(id);
  clearTimeout(timer);
  if (error) reject(Error(error.message)); else resolve(result);
});
const call = (method, params) => new Promise((resolve,reject) => {
  const id = ++seq;
  const timer = setTimeout(() => { pending.delete(id); reject(Error(method + " timed out")); }, 8000);
  pending.set(id,{resolve,reject,timer});
  socket.send(JSON.stringify({method,params,id}));
});
async function run(expression) {
  const reply = await call("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true});
  if (reply.exceptionDetails) throw Error(reply.exceptionDetails.exception.description);
  return reply.result.value;
}
async function wait(expression) {
  for (let i=0;i<40;i++) {
    if (await run(expression)) return;
    await sleep(100);
  }
  throw Error("Browser wait failed: " + expression);
}
try {
  await wait("!!document.getElementById('auth-panel') && !document.getElementById('auth-panel').hidden");
  const fixture = 'return "<script>window.criderExecuted = true</script>"';
  await run(`(async()=>{
    const headers={"X-CriderCloud":"upload","Content-Type":"application/json"};
    const login=await fetch("/api/auth/login",{method:"POST",headers,
      body:JSON.stringify({username:"owner",password:${JSON.stringify(process.env.CRIDER_TEST_PASSWORD)}})});
    if (!login.ok) throw Error("Login failed");
    const result=await fetch("/api/files?name=fixture.py",{method:"POST",
      headers:{"X-CriderCloud":"upload","Content-Type":"application/octet-stream"},body:${JSON.stringify(fixture)}});
    if (result.status!==201) throw Error("Fixture upload failed");
  })()`);
  await call("Page.reload");
  await wait("!!document.querySelector('[aria-label=\"View fixture.py\"]')");
  await run("document.querySelector('[aria-label=\"View fixture.py\"]').click()");
  await wait("!!document.querySelector('#text-code .token-keyword')");
  assert.equal(await run("document.querySelector('#text-code .line-content').textContent"),fixture);
  assert.equal(await run("window.criderExecuted === undefined"),true);
  await run("document.getElementById('text-find').value='criderExecuted'; document.getElementById('text-find-next').click()");
  assert.equal(await run("document.getElementById('text-status').textContent"),"Match on line 1");
  await run("document.getElementById('text-edit').click()");
  await wait("document.getElementById('editor').open");
  await run("document.getElementById('editor-save-as').click(); document.getElementById('editor-name').value='copy.py'; document.getElementById('editor-body').value='return 42'; document.getElementById('editor-save').click()");
  await wait("!!document.querySelector('[aria-label=\"View copy.py\"]')");
  assert.equal(await run("!!document.querySelector('[aria-label=\"View fixture.py\"]')"),true);
  console.log("Chromium: login, upload, inert preview, highlighting, search, edit and Save As passed.");
} finally {
  socket.close();
}
