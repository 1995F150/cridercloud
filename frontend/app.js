"use strict";
const get = id => document.getElementById(id);
const et = (tag, text) => { const node = document.createElement(tag); node.textContent = text; return node; };
const state = { folders: [], trash: false, refresh: 0, uploading: false };
const inviteAddresses = {
  lan: "https://192.168.0.10:12443/",
  tailnet: "https://pve.tailb1a140.ts.net:11443/",
};
const mutation = { "X-CriderCloud": "upload" };
const path = id => "/api/files/" + encodeURIComponent(id);
const units = ["B", "KB", "MB", "GB", "TB"];
const format = bytes => {
  let i = 0;
  while (bytes >= 1000 && i < units.length - 1) { bytes /= 1000; i++; }
  return new Intl.NumberFormat(undefined, {maximumFractionDigits: i ? 2 : 0}).format(bytes) + " " + units[i];
};
const notify = message => { get("notice").textContent = message; };
const currentFolder = () => state.folders.at(-1)?.id || null;
async function api(url, method = "GET", body) {
  const init = {method};
  if (method !== "GET") init.headers = {...mutation};
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetch(url, init);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : "Request failed (" + response.status + ")");
  }
  return response.json();
}
function button(text, action) {
  const node = et("button", text);
  node.onclick = () => void Promise.resolve().then(action).catch(error => notify(error.message));
  return node;
}
function openFolder(row) {
  if (get("search").value) state.folders = [];
  state.folders.push({id:row.id,name:row.name});
  get("search").value = "";
  return refresh();
}
function nameDialog(title, previous, action) {
  get("dialog-title").textContent = title;
  get("name").value = previous;
  get("name-dialog").showModal();
  get("name-form").onsubmit = async event => {
    event.preventDefault();
    const name = get("name").value.trim();
    if (!name) return;
    get("name-dialog").close();
    try { await action(name); await refresh(); }
    catch (error) { notify(error.message); }
  };
}
const editLimit = 1024 * 1024;
let editing = null;

async function openEditor(row) {
  let original = "";
  if (row) {
    const metadata = await api(path(row.id) + "/text");
    if (!metadata.editable) throw new Error("This file can be viewed but cannot be edited.");
    const response = await fetch(path(row.id));
    if (!response.ok) throw new Error("Could not open file (" + response.status + ")");
    const data = await response.arrayBuffer();
    if (data.byteLength > editLimit) throw new Error("Editor limit is 1 MiB.");
    original = new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(data);
    if (original.includes("\0")) throw new Error("This file is not plain text.");
  }
  editing = {row, original: original.replace(/\r\n?/g,"\n"), parent: row ? row.parent : currentFolder(), crlf: original.includes("\r\n") && !original.replaceAll("\r\n","").includes("\n")};
  get("editor-title").textContent = row ? "Edit file" : "New text file";
  get("editor-name").value = row?.name ?? "untitled.txt";
  get("editor-name").readOnly = !!row;
  get("editor-body").value = original;
  get("editor-status").textContent = row ? "Saving keeps the previous version in this folder and counts it toward storage." : "";
  get("editor").showModal();
}
const editorChanged = () => editing && (get("editor-body").value !== editing.original ||
  get("editor-name").value !== (editing.row?.name ?? "untitled.txt"));
function canDismissEditor() {
  return !get("editor-save").disabled && (!editorChanged() || confirm("Discard unsaved changes?"));
}
get("editor-close").onclick = () => { if (canDismissEditor()) get("editor").close(); };
get("editor-save-as").onclick = () => {
  editing.saveAs = true;
  const name = get("editor-name");
  name.readOnly = false;
  name.value = "Copy of " + name.value;
  name.select();
  get("editor-status").textContent = "Choose a name, then Save to create a separate file.";
};
get("editor").addEventListener("close", () => { editing = null; });
window.addEventListener("beforeunload", event => {
  if (get("editor").open && editorChanged()) { event.preventDefault(); event.returnValue = ""; }
});
function findEditorText() {
  const needle = get("editor-find").value;
  if (!needle) return;
  const field = get("editor-body");
  let index = field.value.indexOf(needle,field.selectionEnd);
  if (index < 0) index = field.value.indexOf(needle);
  if (index < 0) { get("editor-status").textContent = "No match."; return; }
  field.focus();
  field.setSelectionRange(index,index+needle.length);
}
get("editor-find-next").onclick = findEditorText;
get("editor-replace").onclick = () => {
  const field = get("editor-body");
  const needle = get("editor-find").value;
  if (needle && field.value.slice(field.selectionStart,field.selectionEnd) === needle) {
    field.focus();
    document.execCommand("insertText",false,get("editor-replacement").value);
  }
  findEditorText();
};
get("editor").addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
    event.preventDefault();
    get("editor-form").requestSubmit();
  }
});
get("editor-body").addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
  const field = event.currentTarget;
  const position = field.selectionStart;
  const start = field.value.lastIndexOf("\n",position-1)+1;
  const indentation = field.value.slice(start,position).match(/^[ \t]+/)?.[0];
  if (indentation) {
    event.preventDefault();
    document.execCommand("insertText",false,"\n"+indentation);
  }
});
get("new-text").onclick = () => openEditor(null);
get("editor").addEventListener("cancel", event => {
  if (!canDismissEditor()) event.preventDefault();
});
get("editor-form").onsubmit = async event => {
  event.preventDefault();
  if (get("editor-save").disabled) return;
  const {row, parent, crlf, saveAs} = editing;
  const name = row && !saveAs ? row.name : get("editor-name").value.trim();
  const body = get("editor-body").value;
  const bytes = new TextEncoder().encode(crlf ? body.replaceAll("\n","\r\n") : body);
  const status = get("editor-status");
  if (!name || bytes.length > editLimit || body.includes("\0")) {
    status.textContent = "Enter a filename and keep the text under 1 MiB.";
    return;
  }
  const params = new URLSearchParams({name});
  if (parent) params.set("parent",parent);
  if (row && !saveAs) params.set("edit",row.id);
  get("editor-save").disabled = get("editor-close").disabled = get("editor-save-as").disabled = true;
  try {
    const response = await fetch("/api/files?" + params, {method:"POST",
      headers:{...mutation,"Content-Type":"application/octet-stream"}, body:bytes});
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === "string" ? data.detail : "Save failed (" + response.status + ")");
    }
    get("editor").close();
    notify("Saved " + name);
    await refresh();
  } catch (error) {
    if (get("editor").open) status.textContent = error.message;
    else notify(error.message);
  } finally {
    get("editor-save").disabled = get("editor-close").disabled = get("editor-save-as").disabled = false;
  }
};

let viewing = null;
const codeToken = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\/\/.*|#.*|\b(?:def|return|class|if|else|for|while|import|from|const|let|var|function|public|private|SELECT|FROM|WHERE|true|false|null|None|True|False)\b|\b\d+(?:\.\d+)?\b)/g;
const codeName = /(?:\.(?:py|js|ts|jsx|tsx|html?|css|c|h|cpp|cs|java|kt|swift|rs|go|php|lua|sql|sh|bash|zsh|ps1|bat|cmd|jsonl?|xml|ya?ml|toml|ini|cfg|conf|md)|dockerfile|makefile)$/i;

function highlight(line, content, enabled) {
  if (!enabled) { content.textContent = line; return; }
  let cursor = 0;
  for (const match of line.matchAll(codeToken)) {
    content.append(document.createTextNode(line.slice(cursor,match.index)));
    const token = et("span", match[0]);
    token.className = /^["']/.test(match[0]) ? "token-string" : /^(?:#|\/\/)/.test(match[0]) ? "token-comment" :
      /^\d/.test(match[0]) ? "token-number" : "token-keyword";
    content.append(token);
    cursor = match.index + match[0].length;
  }
  content.append(document.createTextNode(line.slice(cursor)));
}

async function loadTextPage(index) {
  const state = viewing;
  const page = state.pages[index];
  const status = get("text-status");
  get("text-previous").disabled = get("text-next").disabled = true;
  const suffix = page.offset === null ? "" : "?offset=" + page.offset;
  try {
    const payload = await api(path(state.row.id) + "/text" + suffix);
    if (viewing !== state) return;
    const {text,encoding,next_offset,editable} = payload;
    state.index = index;
    state.data = payload;
    state.match = -1;
    const lines = text.replace(/\r\n?/g,"\n").split("\n");
    if (next_offset !== null && lines.at(-1) === "") lines.pop();
    const displayed = lines.map((line, i) => {
      const row = et("span","");
      row.className = "code-line";
      const number = et("span",String(page.line+i));
      number.className = "line-number";
      number.setAttribute("aria-hidden","true");
      const content = et("span","");
      content.className = "line-content";
      highlight(line,content,codeName.test(state.row.name));
      row.append(number,content);
      return row;
    });
    get("text-code").replaceChildren(...displayed);
    get("text-code").scrollTop = 0;
    if (next_offset !== null && !state.pages[index+1]) {
      state.pages[index+1] = {offset:next_offset,line:page.line+(text.match(/\n/g)?.length ?? 0)};
    }
    get("text-meta").textContent = format(payload.size) + " · " + new Date(payload.modified).toLocaleString() + " · " + encoding.toUpperCase();
    get("text-edit").hidden = !editable;
    get("text-copy-all").disabled = payload.size > editLimit;
    get("text-copy").disabled = false;
    get("text-previous").disabled = index === 0;
    get("text-next").disabled = next_offset === null;
    status.textContent = "Page " + (index+1);
  } catch (error) {
    if (viewing === state) {
      get("text-previous").disabled = state.index === 0;
      status.textContent = error.message;
    }
  }
}
function openTextViewer(row) {
  viewing = {row, index:0, pages:[{offset:null,line:1}], data:null, match:-1};
  get("text-title").textContent = row.name;
  get("text-meta").textContent = format(row.size) + " · " + new Date(row.modified).toLocaleString();
  const link = get("text-download");
  link.href = path(row.id);
  link.download = row.name;
  get("text-code").replaceChildren();
  get("text-find").value = "";
  get("text-edit").hidden = true;
  for (const id of ["text-copy","text-copy-all","text-previous","text-next"]) get(id).disabled = true;
  get("text-tools").hidden = !row.text_candidate;
  get("text-code").hidden = !row.text_candidate;
  get("text-status").textContent = row.text_candidate ? "Loading preview…" : "This file is available to download.";
  get("text-viewer").showModal();
  if (row.text_candidate) void loadTextPage(0);
}
get("text-viewer").addEventListener("close", () => { viewing = null; get("text-code").replaceChildren(); });
get("text-next").onclick = () => loadTextPage(viewing.index+1);
get("text-previous").onclick = () => loadTextPage(viewing.index-1);
get("text-edit").onclick = async () => {
  const row = viewing.row;
  get("text-viewer").close();
  try { await openEditor(row); } catch (error) { notify(error.message); }
};
get("text-find-next").onclick = async () => {
  const state = viewing;
  const term = get("text-find").value.toLowerCase();
  if (!state?.data || state.searching || !term) return;
  const next = get("text-find-next");
  state.searching = next.disabled = true;
  try {
    for (let checked = 0; checked < 8 && viewing === state; checked++) {
      const lines = Array.from(get("text-code").children);
      for (const line of lines) line.classList.remove("match");
      for (let index = state.match+1; index < lines.length; index++) {
        if (lines[index].lastElementChild.textContent.toLowerCase().includes(term)) {
          lines[index].classList.add("match");
          lines[index].scrollIntoView({block:"nearest"});
          state.match = index;
          get("text-status").textContent = "Match on line " + lines[index].firstElementChild.textContent;
          return;
        }
      }
      if (state.data.next_offset === null) {
        state.match = -1;
        get("text-status").textContent = "No further matches. Use Previous page to search earlier text.";
        return;
      }
      if (checked === 7) break;
      const prior = state.index;
      await loadTextPage(prior+1);
      if (viewing !== state || state.index === prior) return;
    }
    if (viewing === state) get("text-status").textContent = "Searched eight pages. Choose Next page to continue.";
  } finally {
    state.searching = next.disabled = false;
  }
};
get("text-find").addEventListener("input", () => { if (viewing) viewing.match = -1; });
get("text-find").addEventListener("keydown", event => {
  if (event.key === "Enter") { event.preventDefault(); get("text-find-next").click(); }
});
for (const [id,klass] of [["text-wrap","wrapped"],["text-theme","light"],["text-full","expanded"]]) {
  get(id).onclick = () => get(id).setAttribute("aria-pressed", String(get("text-viewer").classList.toggle(klass)));
}
let fontSize = 2;
for (const [id,delta] of [["text-smaller",-1],["text-larger",1]]) {
  get(id).onclick = () => {
    fontSize = Math.max(0,Math.min(5,fontSize+delta));
    get("text-code").dataset.font = fontSize;
  };
}
async function clipboardText(all) {
  const state = viewing;
  if (!state?.data) return;
  try {
    let text = window.getSelection().toString() || state.data.text;
    if (all) {
      if (state.data.size > editLimit) throw new Error("Files over 1 MiB can be copied a page at a time or downloaded.");
      const response = await fetch(path(state.row.id));
      if (!response.ok) throw new Error("Could not read file.");
      text = new TextDecoder(state.data.encoding,{fatal:true}).decode(await response.arrayBuffer());
    }
    await navigator.clipboard.writeText(text);
    if (viewing === state) get("text-status").textContent = "Copied.";
  } catch (error) {
    if (viewing === state) get("text-status").textContent = error.message || "Clipboard unavailable.";
  }
}
get("text-copy").onclick = () => clipboardText(false);
get("text-copy-all").onclick = () => clipboardText(true);

const imageTypes = new Set(["PNG","JPG","JPEG","GIF","WEBP","AVIF"]);
const videoTypes = new Set(["MP4","M4V","MOV","WEBM","OGV"]);
function previewKind(extension) {
  if (imageTypes.has(extension)) return "image";
  if (videoTypes.has(extension)) return "video";
  if (extension === "PDF") return "pdf";
  return null;
}
const previewUrl = id => path(id) + "/preview";

function openPreview(row, kind) {
  const dialog = get("preview");
  const status = get("preview-status");
  get("preview-title").textContent = row.name;
  status.textContent = "";
  const media = document.createElement({image:"img",video:"video",pdf:"iframe"}[kind]);
  media.src = previewUrl(row.id);
  if (kind === "image") media.alt = row.name;
  if (kind === "pdf") media.title = row.name;
  if (kind === "video") {
    media.controls = true;
    media.preload = "metadata";
    media.playsInline = true;
  }
  media.addEventListener("error", () => {
    status.textContent = "This file could not be previewed in your browser. You can download it below.";
  });
  get("preview-content").replaceChildren(media);
  get("preview-open").href = media.src;
  const download = get("preview-download");
  download.href = path(row.id);
  download.download = row.name;
  dialog.showModal();
}
get("preview").addEventListener("close", () => {
  get("preview-content").replaceChildren();
  get("preview-title").textContent = "";
  get("preview-open").removeAttribute("href");
  get("preview-download").removeAttribute("href");
});

function entry(row) {
  const tr = document.createElement("tr");
  const name = et("td", "");
  const extension = row.kind === "file" ? row.name.match(/\.([a-z0-9]{1,12})$/i)?.[1].toUpperCase() : null;
  const kind = !state.trash && row.size > 0 ? previewKind(extension) : null;
  if (row.kind === "folder" && !state.trash) {
    const folder = button("Folder · " + row.name, () => openFolder(row));
    folder.className = "folder";
    name.append(folder);
  } else if (row.kind === "file" && !state.trash && row.text_candidate) {
    const view = button(row.name, () => openTextViewer(row));
    view.className = "folder";
    view.setAttribute("aria-label", "View " + row.name);
    name.append(view);
  } else if (kind) {
    const preview = button(row.name, () => openPreview(row,kind));
    preview.className = "file-preview";
    if (kind === "image" && row.size <= 8 * 1024 * 1024) {
      const thumbnail = document.createElement("img");
      thumbnail.className = "file-thumbnail";
      thumbnail.loading = "lazy";
      thumbnail.decoding = "async";
      thumbnail.alt = "";
      thumbnail.src = previewUrl(row.id);
      thumbnail.addEventListener("error", () => thumbnail.remove(), {once:true});
      preview.prepend(thumbnail);
    }
    name.append(preview);
  } else if (row.kind === "file" && !state.trash) {
    const info = button(row.name, () => openTextViewer(row));
    info.className = "folder";
    name.append(info);
  } else name.textContent = row.kind === "folder" ? "Folder · " + row.name : row.name;
  if (extension) {
    const label = et("small", extension);
    label.className = "file-type";
    name.append(label);
  }
  const actions = et("td", "");
  const controls = et("div", "");
  controls.className = "row-actions";
  if (state.trash) {
    controls.append(button("Restore", async () => {
      await api("/api/trash/" + row.id + "/restore", "POST"); await refresh();
    }));
    controls.append(button("Delete forever", async () => {
      if (!confirm("Permanently delete this item and its contents?")) return;
      await api("/api/trash/" + row.id, "DELETE"); await refresh();
    }));
  } else {
    if (row.kind === "file") {
      const link = et("a", "Download");
      link.href = path(row.id); link.download = row.name; controls.append(link);
    }
    controls.append(button("Rename", () => nameDialog("Rename", row.name,
      async name => api(path(row.id), "PATCH", {name}))));
    controls.append(button("Move to bin", async () => { await api(path(row.id), "DELETE"); await refresh(); }));
  }
  actions.append(controls);
  tr.append(name, et("td", new Date(row.modified).toLocaleString()), et("td", row.kind === "folder" ? "—" : format(row.size)), actions);
  return tr;
}
async function refresh() {
  const version = ++state.refresh;
  const q = get("search").value.trim();
  const params = new URLSearchParams();
  if (state.trash) params.set("trash", "true");
  else if (q) params.set("q", q);
  else if (currentFolder()) params.set("parent", currentFolder());
  const [rows, sizes] = await Promise.all([api("/api/files?" + params), api("/api/storage")]);
  if (version !== state.refresh) return;
  get("heading").textContent = state.trash ? "Recycle bin" : q ? "Search results" : state.folders.at(-1)?.name || "My files";
  get("back").hidden = state.trash || !!q || !currentFolder();
  get("search").hidden = state.trash;
  get("create-actions").hidden = state.trash || !!q;
  for (const [tab,selected] of [["files-tab",!state.trash],["trash-tab",state.trash]]) {
    if (selected) get(tab).setAttribute("aria-current","page"); else get(tab).removeAttribute("aria-current");
  }
  get("entries").replaceChildren(...rows.map(entry));
  get("empty").hidden = rows.length > 0;
  get("empty").textContent = q ? "No matching files." : state.trash ? "The recycle bin is empty." : "This folder is empty.";
  get("capacity").max = sizes.total;
  get("capacity").value = sizes.used;
  get("used").textContent = format(sizes.used) + " used of " + format(sizes.total);
  get("remaining").textContent = format(sizes.remaining) + " available";
  get("trash-usage").textContent = format(sizes.trash) + " in recycle bin";
}
function upload(file, parent) {
  return new Promise((resolve, reject) => {
    const query = new URLSearchParams({name:file.name});
    if(parent) query.set("parent",parent);
    const request = new XMLHttpRequest();
    request.open("POST","/api/files?" + query);
    request.responseType = "json";
    request.setRequestHeader("Content-Type","application/octet-stream");
    request.setRequestHeader("X-CriderCloud","upload");
    request.upload.onprogress = event => {
      if (event.lengthComputable) get("upload-progress").value = 100 * event.loaded / event.total;
    };
    request.onload = () => request.status === 201 ? resolve() :
      reject(new Error(request.response?.detail || "Upload failed (" + request.status + ")"));
    request.onerror = () => reject(new Error("Connection lost during upload"));
    request.send(file);
  });
}
const runRefresh = () => refresh().catch(error => notify(error.message));
get("new-folder").onclick = () => nameDialog("New folder", "", name => api("/api/folders", "POST", {name,parent:currentFolder()}));
get("cancel-name").onclick = () => get("name-dialog").close();
get("back").onclick = () => { state.folders.pop(); runRefresh(); };
get("search").oninput = runRefresh;
get("files-tab").onclick = () => { state.trash=false; get("search").value=""; runRefresh(); };
get("trash-tab").onclick = () => { state.trash=true; get("search").value=""; runRefresh(); };
get("upload").onclick = () => get("file-input").click();
get("file-input").onchange = async event => {
  if (state.uploading) return;
  const files = Array.from(event.target.files);
  const parent = currentFolder();
  state.uploading=true;
  get("upload").disabled=true;
  get("upload-progress").hidden=false;
  let completed=0;
  try {
    for (const file of files) {
      notify("Uploading "+file.name+"…");
      get("upload-progress").value=0;
      await upload(file,parent); completed++;
    }
    notify(completed === 1 ? "File uploaded." : completed + " files uploaded.");
  } catch (error) { notify(error.message); }
  finally {
    state.uploading=false;
    get("upload-progress").hidden=true;
    get("upload").disabled=false;
    event.target.value="";
    runRefresh();
  }
};

const inviteToken = new URLSearchParams(location.hash.slice(1)).get("invite");
if (inviteToken) history.replaceState(null, "", location.pathname + location.search);

function showSignIn(signup) {
  get("workspace").hidden = true;
  get("auth-panel").hidden = false;
  get("auth-panel").querySelector("h1").textContent = signup ? "Create a CriderCloud account" : "Sign in to CriderCloud";
  get("auth-submit").textContent = signup ? "Create account" : "Sign in";
  get("login-password").autocomplete = signup ? "new-password" : "current-password";
  get("login-password").minLength = signup ? 12 : 0;
  get("auth-help").textContent = signup ? "Choose a password with at least 12 characters." :
    "New here? Open an invitation link from the owner.";
}
function showWorkspace(account) {
  get("auth-panel").hidden = true;
  get("workspace").hidden = false;
  get("account-label").textContent = "Signed in as " + account.username;
  get("invite-settings").hidden = !account.can_invite;
  get("invite-share").hidden = true;
  for (const kind of Object.keys(inviteAddresses)) get("invite-" + kind).value = "";
  state.folders = [];
  state.trash = false;
  get("search").value = "";
  get("entries").replaceChildren();
  runRefresh();
}
get("auth-form").onsubmit = async event => {
  event.preventDefault();
  const signup = Boolean(inviteToken);
  const body = {username: get("login-user").value, password: get("login-password").value};
  if (signup) body.invite = inviteToken;
  get("auth-submit").disabled = true;
  get("auth-status").textContent = "";
  try {
    showWorkspace(await api(signup ? "/api/auth/signup" : "/api/auth/login", "POST", body));
    get("login-password").value = "";
  } catch (error) { get("auth-status").textContent = error.message; }
  finally { get("auth-submit").disabled = false; }
};

function toggleNavigation(open) {
  get("cloud-nav").hidden = !open;
  get("nav-toggle").setAttribute("aria-expanded", String(open));
}
get("nav-toggle").onclick = () => toggleNavigation(get("cloud-nav").hidden);
for (const id of ["files-tab", "trash-tab"]) {
  get(id).addEventListener("click", () => toggleNavigation(false));
}
get("logout").onclick = async () => {
  try {
    await api("/api/auth/logout", "POST");
    location.replace(location.pathname);
  } catch (error) { notify(error.message); }
};
async function listInvites() {
  const invites = await api("/api/invites");
  get("invites").replaceChildren(...invites.map(row => {
    const expired = row.expires * 1000 <= Date.now();
    const item = et("li", row.used_by ? "Joined as " + row.used_by : row.revoked ? "Revoked" :
      expired ? "Expired" : "Expires " + new Date(row.expires * 1000).toLocaleString());
    if (!row.used_by && !row.revoked && !expired) {
      const revoke = et("button", "Revoke");
      revoke.onclick = () => settingsAction(async () => {
        await api("/api/invites/" + row.id, "DELETE");
        await listInvites();
      });
      item.append(" ", revoke);
    }
    return item;
  }));
}
async function settingsAction(action) {
  get("settings-status").textContent = "";
  try { await action(); }
  catch (error) { get("settings-status").textContent = error.message; }
}
get("settings-tab").onclick = () => settingsAction(async () => {
  toggleNavigation(false);
  get("settings").showModal();
  if (!get("invite-settings").hidden) await listInvites();
});
get("new-invite").onclick = () => settingsAction(async () => {
  const invite = await api("/api/invites", "POST");
  for (const [kind, base] of Object.entries(inviteAddresses)) {
    get("invite-" + kind).value = base + "#invite=" + encodeURIComponent(invite.token);
  }
  get("invite-share").hidden = false;
  await listInvites();
});
for (const kind of Object.keys(inviteAddresses)) {
  get("copy-invite-" + kind).onclick = () => settingsAction(async () => {
    const link = get("invite-" + kind);
    link.select();
    if (!navigator.clipboard) {
      get("settings-status").textContent = "Link selected. Use your browser’s Copy option.";
      return;
    }
    try {
      await navigator.clipboard.writeText(link.value);
      get("settings-status").textContent = "Link copied.";
    } catch {
      get("settings-status").textContent = "Link selected. Use your browser’s Copy option.";
    }
  });
}
if (inviteToken) showSignIn(true);
else api("/api/auth/me").then(showWorkspace).catch(() => showSignIn(false));
