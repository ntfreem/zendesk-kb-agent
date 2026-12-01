import axios from "axios";

const API = `${process.env.REACT_APP_BACKEND_URL}/api`;
const KEY_STORAGE = "ticket_agent_access_key";

// The access key lives only in this browser tab (sessionStorage), never in the build.
export const accessKey = {
  get: () => sessionStorage.getItem(KEY_STORAGE) || "",
  set: (k) => sessionStorage.setItem(KEY_STORAGE, k),
  clear: () => sessionStorage.removeItem(KEY_STORAGE),
};

const http = axios.create();
http.interceptors.request.use((config) => {
  const key = accessKey.get();
  if (key) config.headers["X-Access-Key"] = key;
  return config;
});
http.interceptors.response.use((r) => r, (e) => {
  if (e?.response?.status === 401) {
    accessKey.clear();
    window.dispatchEvent(new Event("access-key-rejected"));
  }
  return Promise.reject(e);
});

export const errorText = (e) => e?.response?.data?.detail
  ? (typeof e.response.data.detail === "string" ? e.response.data.detail : JSON.stringify(e.response.data.detail))
  : e?.message || "Request failed";

export const checkAccessKey = (key) => axios.get(`${API}/health`, { headers: { "X-Access-Key": key } }).then((r) => r.data);

export const api = {
  health: (instance_id) => http.get(`${API}/health`, { params: instance_id ? { instance_id } : {} }).then((r) => r.data),
  samples: () => http.get(`${API}/samples`).then((r) => r.data.samples),
  analyze: (body) => http.post(`${API}/analyze`, body, { timeout: 600000 }).then((r) => r.data),
  search: (body) => http.post(`${API}/kb/search`, body).then((r) => r.data),
  kbStatus: (instance_id) => http.get(`${API}/kb/status`, { params: { instance_id } }).then((r) => r.data),
  kbEntries: (params) => http.get(`${API}/kb/entries`, { params }).then((r) => r.data.entries),
  runs: () => http.get(`${API}/runs`).then((r) => r.data.runs),
  run: (id) => http.get(`${API}/runs/${id}`).then((r) => r.data),
};

export const GROUPS = [
  { key: "knowledge", label: "FAQs and Tech Notes", tone: "border-blue-500/30 bg-blue-500/5 text-blue-400", testid: "source-group-faqs" },
  { key: "ticket_solutions", label: "Past ticket solutions", tone: "border-violet-500/30 bg-violet-500/5 text-violet-400", testid: "source-group-past-tickets" },
  { key: "urls", label: "Web pages", tone: "border-cyan-500/30 bg-cyan-500/5 text-cyan-400", testid: "source-group-web" },
  { key: "documents", label: "Documents", tone: "border-emerald-500/30 bg-emerald-500/5 text-emerald-400", testid: "source-group-docs" },
];
