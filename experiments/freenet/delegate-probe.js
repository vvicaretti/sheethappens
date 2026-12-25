import { FreenetWsApi, DelegateRequest, InboundDelegateMsg } from "@freenetorg/freenet-stdlib";
import {
  ApplicationMessagesT, ClientRequestT, ClientRequestType, DelegateCodeT, DelegateContainerT,
  DelegateKeyT, DelegateRequestType, DelegateType, InboundDelegateMsgType, RegisterDelegateT,
  WasmDelegateV1T,
} from "@freenetorg/freenet-stdlib/client-request";
import { ApplicationMessageT } from "@freenetorg/freenet-stdlib/common";
import { blake3 } from "@noble/hashes/blake3.js";
import { encode, decode } from "cborg";

const state = document.querySelector("#storage-status");
const title = document.querySelector("#project-title");
const save = document.querySelector("#save-project");
const load = document.querySelector("#load-project");
const recordKey = Array.from(new TextEncoder().encode("sheet-happens-storage-probe-v1"));
let connection;
let pending;

function settle(error, response) {
  if (!pending) return;
  const { resolve, reject, timer } = pending;
  pending = undefined;
  clearTimeout(timer);
  if (error) reject(new Error(error));
  else resolve(response);
}

function connect() {
  if (!connection) {
    connection = new Promise((resolve, reject) => {
      const url = new URL("/v1/contract/command", location.href);
      url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const api = new FreenetWsApi(url, {
        onOpen: () => { clearTimeout(timer); resolve(api); },
        onErr: ({ cause }) => settle(cause),
        onDelegateResponse: (response) => settle(null, response),
        onClose: () => { clearTimeout(timer); connection = undefined; reject(new Error("Gateway WebSocket closed")); settle("Gateway WebSocket closed"); },
      }, "");
      const timer = setTimeout(() => { connection = undefined; reject(new Error("Gateway WebSocket did not connect")); }, 5000);
    });
  }
  return connection;
}

function request(api, type, body) {
  return new Promise((resolve, reject) => {
    pending = { resolve, reject, timer: setTimeout(() => settle("Delegate did not respond within 10 seconds"), 10_000) };
    // SDK 0.4.0 exposes the delegate message types but has no public sender for them.
    api.sendRequest(new ClientRequestT(ClientRequestType.DelegateRequest, new DelegateRequest(type, body)));
  });
}

async function project(action) {
  if (!["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) {
    throw new Error("This single-slot storage probe is for a disposable local Freenet node.");
  }
  const wasm = await fetch(new URL("./models/river-storage-probe.wasm", document.baseURI));
  if (!wasm.ok) throw new Error("Provide the River WASM file as described in the prototype README.");
  const bytes = new Uint8Array(await wasm.arrayBuffer());
  const hash = blake3(bytes);
  const params = recordKey;
  const key = new DelegateKeyT(Array.from(blake3(Uint8Array.from([...hash, ...params]))), Array.from(hash));
  const api = await connect();
  const exchange = async (data) => {
    const message = new InboundDelegateMsg(InboundDelegateMsgType.common_ApplicationMessage,
      new ApplicationMessageT(Array.from(encode(data)), [], false));
    const reply = await request(api, DelegateRequestType.ApplicationMessages, new ApplicationMessagesT(key, params, [message]));
    const payload = reply.values.find((value) => value.inbound?.payload?.length)?.inbound.payload;
    if (!payload) throw new Error("The delegate returned no project response.");
    return decode(Uint8Array.from(payload));
  };
  if (action === "save") {
    const code = new DelegateCodeT(Array.from(bytes), Array.from(hash));
    const container = new DelegateContainerT(DelegateType.WasmDelegateV1, new WasmDelegateV1T(params, code, key));
    // Disposable local probe parameters. The node's default storage key is requested.
    await request(api, DelegateRequestType.RegisterDelegate, new RegisterDelegateT(container, Array(32).fill(0), Array(24).fill(0)));
    const value = new TextEncoder().encode(JSON.stringify({ title: title.value, score: { notes: [] }, revisions: [] }));
    const response = await exchange({ StoreRequest: { key: recordKey, value } });
    if (!response.StoreResponse || response.StoreResponse.result?.Err) throw new Error(JSON.stringify(response));
    return "Sample project saved.";
  }
  const { GetResponse: response } = await exchange({ GetRequest: { key: recordKey } });
  if (!response) throw new Error("The delegate returned an unexpected response.");
  if (!response.value) return "No saved project.";
  const saved = JSON.parse(new TextDecoder().decode(Uint8Array.from(response.value)));
  title.value = saved.title;
  return `Loaded saved project: ${saved.title}`;
}

for (const [button, action] of [[save, "save"], [load, "load"]]) {
  button.onclick = async () => {
    save.disabled = load.disabled = true;
    state.textContent = "Contacting local Freenet node…";
    try { state.textContent = await project(action); }
    catch (error) { state.textContent = String(error.message); }
    finally { save.disabled = load.disabled = false; }
  };
}
