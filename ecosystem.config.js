// Credentials come from backend/.env, never from this file.
const fs = require("fs");
const path = require("path");

function loadEnv(file) {
  const out = {};
  try {
    for (const raw of fs.readFileSync(file, "utf8").split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue;
      const i = line.indexOf("=");
      if (i < 1) continue;
      out[line.slice(0, i).trim()] = line.slice(i + 1).trim().replace(/^["']|["']$/g, "");
    }
  } catch (e) {
    throw new Error(`[ecosystem] could not read ${file}: ${e.message}`);
  }
  return out;
}

const ROOT = __dirname;
const ENV = loadEnv(path.join(ROOT, "backend", ".env"));
const need = (k) => {
  const v = ENV[k] || process.env[k] || "";
  if (!v || !v.trim()) {
    throw new Error(`[ecosystem] critical secret ${k} is missing from backend/.env`);
  }
  return v.trim();
};

const VENV_PYTHON = path.join(__dirname, "backend", ".venv", "bin", "python");
const PYTHON = process.env.PYTHON_BIN || (fs.existsSync(VENV_PYTHON) ? VENV_PYTHON : "/usr/bin/python3");
const CLOUDFLARED = process.env.CLOUDFLARED_BIN || "cloudflared";
const BACKEND_DIR = path.join(ROOT, "backend");
const FRONTEND_DIR = path.join(ROOT, "frontend");
const OUTBOUND_LIMITS = JSON.parse(fs.readFileSync(path.join(BACKEND_DIR, "config", "outbound_limits.json"), "utf8"));
function ownedCap(name) {
  const value = OUTBOUND_LIMITS[name];
  if (!Number.isInteger(value) || value < 0) {
    throw new Error("[ecosystem] outbound cap " + name + " is missing");
  }
  return String(value);
}

function resolveNuravedaDir() {
  const candidates = [
    process.env.NURAVEDA_DIR,
    ENV.NURAVEDA_DIR,
    path.resolve(ROOT, "..", "ai-voice-agent"),
    path.resolve(ROOT, "..", "ai-voice-agent-purity"),
    path.join(ROOT, "ai-voice-agent"),
  ].filter(Boolean);
  for (const c of candidates) {
    const abs = path.resolve(c);
    if (fs.existsSync(path.join(abs, "src", "server.js"))) return abs;
    if (fs.existsSync(path.join(abs, "src", "livekit-agent.js"))) return abs;
  }
  return null;
}

const NURAVEDA_DIR = resolveNuravedaDir();

function mustExist(label, filePath) {
  if (!fs.existsSync(filePath)) {
    throw new Error(`[ecosystem] ${label} missing at ${filePath}`);
  }
  return filePath;
}

mustExist("backend run_server.py", path.join(BACKEND_DIR, "run_server.py"));
mustExist("backend worker.py", path.join(BACKEND_DIR, "worker.py"));
mustExist("backend report_bridge.py", path.join(BACKEND_DIR, "report_bridge.py"));
if (NURAVEDA_DIR) {
  mustExist("nuraveda server", path.join(NURAVEDA_DIR, "src", "server.js"));
  mustExist("nuraveda livekit agent", path.join(NURAVEDA_DIR, "src", "livekit-agent.js"));
} else {
  console.warn(
    "[ecosystem] NURAVEDA_DIR not found -- omitting nuraveda-voice apps. " +
      "Set NURAVEDA_DIR to enable LiveKit. Purity API/worker still start."
  );
}

const apps = [
    {
      name: "purity-mcp",
      script: path.join(BACKEND_DIR, ".venv", "bin", "python"),
      args: "run_mcp_server.py",
      cwd: BACKEND_DIR,
      interpreter: "none",
      autorestart: true,
      restart_delay: 1000,
      max_restarts: 50,
      min_uptime: 3000,
      kill_timeout: 5000,
      env: {
        PYTHONUNBUFFERED: "1",
        MCP_PORT: "8004",
        DND_SUPPRESSION_FILE: need("DND_SUPPRESSION_FILE"),
        API_ADMIN_SECRET: ENV.API_ADMIN_SECRET || "",
        RECORDING_AGENT_API_TOKEN: ENV.RECORDING_AGENT_API_TOKEN || "",
        GEMINI_MCP_TOKEN: ENV.GEMINI_MCP_TOKEN || "",
        GEMINI_MCP_OAUTH_CLIENT_ID: ENV.GEMINI_MCP_OAUTH_CLIENT_ID || "",
        GEMINI_MCP_OAUTH_CLIENT_SECRET: ENV.GEMINI_MCP_OAUTH_CLIENT_SECRET || "",
        GEMINI_MCP_PUBLIC_URL: ENV.GEMINI_MCP_PUBLIC_URL || "https://api.p3online.in/mcp",
        GEMINI_MCP_ISSUER_URL: ENV.GEMINI_MCP_ISSUER_URL || "https://api.p3online.in",
        B2B_COLD_OUTREACH_ENABLED: ENV.B2B_COLD_OUTREACH_ENABLED || "0",
        EMAIL_SENDING_ENABLED: ENV.EMAIL_SENDING_ENABLED || "0",
      },
    },
    {
      name: "purity-api",
      script: PYTHON,
      args: "run_server.py",
      cwd: BACKEND_DIR,
      interpreter: "none",
      autorestart: true,
      restart_delay: 1000,
      max_restarts: 50,
      min_uptime: 3000,
      kill_timeout: 5000,
      env: {
        PYTHONUNBUFFERED: "1",
        API_ADMIN_SECRET: need("API_ADMIN_SECRET"),
        RECORDING_AGENT_API_TOKEN: ENV.RECORDING_AGENT_API_TOKEN || "",
        GEMINI_MCP_TOKEN: ENV.GEMINI_MCP_TOKEN || "",
        GEMINI_MCP_OAUTH_CLIENT_ID: ENV.GEMINI_MCP_OAUTH_CLIENT_ID || "",
        GEMINI_MCP_OAUTH_CLIENT_SECRET: ENV.GEMINI_MCP_OAUTH_CLIENT_SECRET || "",
        GEMINI_MCP_PUBLIC_URL: ENV.GEMINI_MCP_PUBLIC_URL || "https://api.p3online.in/mcp",
        GEMINI_MCP_ISSUER_URL: ENV.GEMINI_MCP_ISSUER_URL || "https://api.p3online.in",
        EMAIL_HOLD_LEAD_IDS: ENV.EMAIL_HOLD_LEAD_IDS || "",
        EMAIL_LEAD_MIN_GAP_HOURS: ENV.EMAIL_LEAD_MIN_GAP_HOURS || "",
        EMAIL_DAILY_CAP: ENV.EMAIL_DAILY_CAP || "",
        EMAIL_ALLOW_SUNDAY: ENV.EMAIL_ALLOW_SUNDAY || "",
        OUTREACH_ALLOW_LIST: ENV.OUTREACH_ALLOW_LIST || "",
        WHATSAPP_COOLDOWN_HOURS: ENV.WHATSAPP_COOLDOWN_HOURS || "",
        DOC_CATALOGUE: ENV.DOC_CATALOGUE || "",
        DOC_FSSAI: ENV.DOC_FSSAI || "",
        DOC_GST: ENV.DOC_GST || "",
        DOC_MSME: ENV.DOC_MSME || "",
        DOC_PAN: ENV.DOC_PAN || "",
        DOC_PRICELIST: ENV.DOC_PRICELIST || "",
        DOC_PROFILE: ENV.DOC_PROFILE || "",
        FOUNDER_ALERT_PHONE: ENV.FOUNDER_ALERT_PHONE || "",
        FOUNDER_ALERT_SEND: ENV.FOUNDER_ALERT_SEND || "",
        NVIDIA_API_KEY: ENV.NVIDIA_API_KEY || "",
        NVIDIA_MODELS: ENV.NVIDIA_MODELS || "",
        NVIDIA_REASONING_EFFORT: ENV.NVIDIA_REASONING_EFFORT || "",
        CEREBRAS_ENABLED: ENV.CEREBRAS_ENABLED || "",
        SERPER_API_KEY: ENV.SERPER_API_KEY || "",
        API_BASE_URL: ENV.API_BASE_URL || "",
        PPP_DIR: ENV.PPP_DIR || "",
        KLAVIYO_PRIVATE_KEY: ENV.KLAVIYO_PRIVATE_KEY || "",
        KLAVIYO_WHATSAPP_LIST_ID: ENV.KLAVIYO_WHATSAPP_LIST_ID || "",
        KLAVIYO_STOCKIST_LIST_ID: ENV.KLAVIYO_STOCKIST_LIST_ID || "",
        KLAVIYO_WA_SYNC_ENABLED: ENV.KLAVIYO_WA_SYNC_ENABLED || "",
        PURITY_BEANS_CATALOGUE_URL: ENV.PURITY_BEANS_CATALOGUE_URL || "",
        AISENSY_API_KEY: ENV.AISENSY_API_KEY || "",
        AISENSY_CAMPAIGN_NAME: ENV.AISENSY_CAMPAIGN_NAME || "",
        DND_SUPPRESSION_FILE: need("DND_SUPPRESSION_FILE"),
        AUTO_WARM_ENABLED: ENV.AUTO_WARM_ENABLED || "0",
        SMART_OUTREACH_ENABLED: ENV.SMART_OUTREACH_ENABLED || "0",
        AUTO_OUTREACH_ENABLED: ENV.AUTO_OUTREACH_ENABLED || "0",
        WA_BLOCK_COOLDOWN_HOURS: '72',
        WHATSAPP_PACER_ENABLED: ENV.WHATSAPP_PACER_ENABLED || "0",
        AI_CALLING_KILL_SWITCH: ENV.AI_CALLING_KILL_SWITCH || "1",
        TRAI_PROMOTIONAL_CALLING_COMPLIANT: ENV.TRAI_PROMOTIONAL_CALLING_COMPLIANT || "0",
        TRAI_PROMOTIONAL_CALLER_ID: ENV.TRAI_PROMOTIONAL_CALLER_ID || "",
        TRAI_DLT_PE_ID: ENV.TRAI_DLT_PE_ID || "",
        TRAI_DLT_TELEMARKETER_ID: ENV.TRAI_DLT_TELEMARKETER_ID || "",
        TRAI_AUTODIALER_DECLARED: ENV.TRAI_AUTODIALER_DECLARED || "0",
        TRAI_AUTODIALER_DECLARATION_REF: ENV.TRAI_AUTODIALER_DECLARATION_REF || "",
        TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED: ENV.TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED || "0",
        TRAI_AUTODIALER_DECLARATION_REF: ENV.TRAI_AUTODIALER_DECLARATION_REF || "",
        TRAI_DCA_SCRUBBING_REF: ENV.TRAI_DCA_SCRUBBING_REF || "",
        TRAI_PROVIDER_APPROVAL_REF: ENV.TRAI_PROVIDER_APPROVAL_REF || "",
        TRAI_ALLOW_MOBILE_CLI_COLD: "0",
        TRAI_SERVICE_CALLING_COMPLIANT: ENV.TRAI_SERVICE_CALLING_COMPLIANT || "0",
        TRAI_SERVICE_CALLER_ID: ENV.TRAI_SERVICE_CALLER_ID || "",
        TRAI_SERVICE_PROVIDER_APPROVAL_REF: ENV.TRAI_SERVICE_PROVIDER_APPROVAL_REF || "",
        TRAI_SERVICE_OTHER_SERIES_APPROVED: ENV.TRAI_SERVICE_OTHER_SERIES_APPROVED || "0",
        TRAI_SERVICE_OTHER_SERIES_APPROVAL_REF: ENV.TRAI_SERVICE_OTHER_SERIES_APPROVAL_REF || "",
        TRAI_DCA_SCRUBBING_REF: ENV.TRAI_DCA_SCRUBBING_REF || "",
        TRAI_PROVIDER_APPROVAL_REF: ENV.TRAI_PROVIDER_APPROVAL_REF || "",
        TRAI_PROMOTIONAL_CALLING_COMPLIANT: ENV.TRAI_PROMOTIONAL_CALLING_COMPLIANT || "0",
        TRAI_PROMOTIONAL_CALLER_ID: ENV.TRAI_PROMOTIONAL_CALLER_ID || "",
        TRAI_DLT_PE_ID: ENV.TRAI_DLT_PE_ID || "",
        TRAI_DLT_TELEMARKETER_ID: ENV.TRAI_DLT_TELEMARKETER_ID || "",
        TRAI_AUTODIALER_DECLARED: ENV.TRAI_AUTODIALER_DECLARED || "0",
        TRAI_AUTODIALER_DECLARATION_REF: ENV.TRAI_AUTODIALER_DECLARATION_REF || "",
        TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED: ENV.TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED || "0",
        TRAI_AUTODIALER_DECLARATION_REF: ENV.TRAI_AUTODIALER_DECLARATION_REF || "",
        TRAI_DCA_SCRUBBING_REF: ENV.TRAI_DCA_SCRUBBING_REF || "",
        TRAI_PROVIDER_APPROVAL_REF: ENV.TRAI_PROVIDER_APPROVAL_REF || "",
        TRAI_ALLOW_MOBILE_CLI_COLD: "0",
        TRAI_SERVICE_CALLING_COMPLIANT: ENV.TRAI_SERVICE_CALLING_COMPLIANT || "0",
        TRAI_SERVICE_CALLER_ID: ENV.TRAI_SERVICE_CALLER_ID || "",
        TRAI_SERVICE_PROVIDER_APPROVAL_REF: ENV.TRAI_SERVICE_PROVIDER_APPROVAL_REF || "",
        TRAI_SERVICE_OTHER_SERIES_APPROVED: ENV.TRAI_SERVICE_OTHER_SERIES_APPROVED || "0",
        TRAI_SERVICE_OTHER_SERIES_APPROVAL_REF: ENV.TRAI_SERVICE_OTHER_SERIES_APPROVAL_REF || "",
        TRAI_DCA_SCRUBBING_REF: ENV.TRAI_DCA_SCRUBBING_REF || "",
        TRAI_PROVIDER_APPROVAL_REF: ENV.TRAI_PROVIDER_APPROVAL_REF || "",
        OUTREACH_AUTO_SEND: ENV.OUTREACH_AUTO_SEND || "0",
        B2B_COLD_OUTREACH_ENABLED: ENV.B2B_COLD_OUTREACH_ENABLED || "0",
        WHATSAPP_PROVIDER: ENV.WHATSAPP_PROVIDER || "klaviyo",
        KLAVIYO_WA_ENABLED: ENV.KLAVIYO_WA_ENABLED || "0",
        KLAVIYO_WA_FLOW_LIVE: ENV.KLAVIYO_WA_FLOW_LIVE || "0",
        AISENSY_ENABLED: ENV.AISENSY_ENABLED || "0",
        WHATSAPP_TEMPLATE: ENV.WHATSAPP_TEMPLATE || "",
        SENDER_EMAIL: ENV.SENDER_EMAIL || "connect@purepantryprovisions.com",
        SENDER_NAME: ENV.SENDER_NAME || "Hiten Jain | Pure Pantry Provisions",
        ZOHO_APP_PASSWORD: need("ZOHO_APP_PASSWORD"),
        CEREBRAS_API_KEY: need("CEREBRAS_API_KEY"),
        SHOPIFY_STORE: ENV.SHOPIFY_STORE || "",
        SHOPIFY_TOKEN: need("SHOPIFY_TOKEN"),
        GOOGLE_MAPS_API_KEY: need("GOOGLE_MAPS_API_KEY"),
        AI_CALLING_ENABLED: ENV.AI_CALLING_ENABLED || "0",
        AI_CALL_COLD_ENABLED: ENV.AI_CALL_COLD_ENABLED || "0",
        AI_CALL_WARM_ONLY: ENV.AI_CALL_WARM_ONLY || "0",
        AI_CALL_PUBLIC_LISTING_ENABLED: ENV.AI_CALL_PUBLIC_LISTING_ENABLED || "0",
        AI_CALL_PUBLIC_LISTING_ATTESTED: ENV.AI_CALL_PUBLIC_LISTING_ATTESTED || "0",
        AI_CALL_PUBLIC_DAILY_CAP: ENV.AI_CALL_PUBLIC_DAILY_CAP || "15",
        CALLER_ID: ENV.CALLER_ID || "",
        CALL_DISCLOSURE_TEXT: ENV.CALL_DISCLOSURE_TEXT || "",
        INDIAMART_WEBHOOK_SECRET: ENV.INDIAMART_WEBHOOK_SECRET || "",
        AUTO_AI_CALLING_ENABLED: "0",
        AI_CALL_CYCLE_MAX_DIALS: ownedCap("AI_CALL_CYCLE_MAX_DIALS"),
        AI_CALL_MAX_INFLIGHT: ownedCap("AI_CALL_MAX_INFLIGHT"),
        AI_CALL_GAP_MIN_SECONDS: '120',
        AI_CALL_GAP_MAX_SECONDS: '300',
        AI_CALL_CALLBACK_MIN_GAP_MIN: '45',
        WA_MAX_PER_HOUR: ownedCap("WA_MAX_PER_HOUR"),
        WA_DAILY_CAP: ownedCap("WA_DAILY_CAP"),
      CALL_OPENER_VARIANTS_APPROVED: ENV.CALL_OPENER_VARIANTS_APPROVED || "e4_micro",
        CALL_OPENER_PRIMARY: ENV.CALL_OPENER_PRIMARY || "e4_micro",
        CALL_OPENER_PRIMARY_SHARE: ENV.CALL_OPENER_PRIMARY_SHARE || "1.00",
      CALL_VARIANT_EPSILON: ENV.CALL_VARIANT_EPSILON || "0.0",
        CALL_RECONCILER_MODE: "write",
        CALL_RECONCILER_STALE_MINUTES: "240",
        EMAIL_SENDING_ENABLED: ENV.EMAIL_SENDING_ENABLED || "0",
      },
    },
    {
      name: "purity-worker",
      script: PYTHON,
      args: "worker.py",
      cwd: BACKEND_DIR,
      interpreter: "none",
      autorestart: true,
      restart_delay: 5000,
      max_restarts: 20,
      min_uptime: 5000,
      kill_timeout: 5000,
      env: {
        PYTHONUNBUFFERED: "1",
        DND_SUPPRESSION_FILE: need("DND_SUPPRESSION_FILE"),
        EMAIL_HOLD_LEAD_IDS: ENV.EMAIL_HOLD_LEAD_IDS || "",
        EMAIL_LEAD_MIN_GAP_HOURS: ENV.EMAIL_LEAD_MIN_GAP_HOURS || "",
        EMAIL_DAILY_CAP: ENV.EMAIL_DAILY_CAP || "",
        EMAIL_ALLOW_SUNDAY: ENV.EMAIL_ALLOW_SUNDAY || "",
        OUTREACH_ALLOW_LIST: ENV.OUTREACH_ALLOW_LIST || "",
        WHATSAPP_COOLDOWN_HOURS: ENV.WHATSAPP_COOLDOWN_HOURS || "",
        DOC_CATALOGUE: ENV.DOC_CATALOGUE || "",
        DOC_FSSAI: ENV.DOC_FSSAI || "",
        DOC_GST: ENV.DOC_GST || "",
        DOC_MSME: ENV.DOC_MSME || "",
        DOC_PAN: ENV.DOC_PAN || "",
        DOC_PRICELIST: ENV.DOC_PRICELIST || "",
        DOC_PROFILE: ENV.DOC_PROFILE || "",
        FOUNDER_ALERT_PHONE: ENV.FOUNDER_ALERT_PHONE || "",
        FOUNDER_ALERT_SEND: ENV.FOUNDER_ALERT_SEND || "",
        NVIDIA_API_KEY: ENV.NVIDIA_API_KEY || "",
        NVIDIA_MODELS: ENV.NVIDIA_MODELS || "",
        NVIDIA_REASONING_EFFORT: ENV.NVIDIA_REASONING_EFFORT || "",
        CEREBRAS_ENABLED: ENV.CEREBRAS_ENABLED || "",
        SERPER_API_KEY: ENV.SERPER_API_KEY || "",
        API_BASE_URL: ENV.API_BASE_URL || "",
        PPP_DIR: ENV.PPP_DIR || "",
        KLAVIYO_PRIVATE_KEY: ENV.KLAVIYO_PRIVATE_KEY || "",
        KLAVIYO_WHATSAPP_LIST_ID: ENV.KLAVIYO_WHATSAPP_LIST_ID || "",
        KLAVIYO_STOCKIST_LIST_ID: ENV.KLAVIYO_STOCKIST_LIST_ID || "",
        KLAVIYO_WA_SYNC_ENABLED: ENV.KLAVIYO_WA_SYNC_ENABLED || "",
        PURITY_BEANS_CATALOGUE_URL: ENV.PURITY_BEANS_CATALOGUE_URL || "",
        AISENSY_API_KEY: ENV.AISENSY_API_KEY || "",
        AISENSY_CAMPAIGN_NAME: ENV.AISENSY_CAMPAIGN_NAME || "",
        AUTO_WARM_ENABLED: ENV.AUTO_WARM_ENABLED || "0",
        SMART_OUTREACH_ENABLED: ENV.SMART_OUTREACH_ENABLED || "0",
        AUTO_OUTREACH_ENABLED: ENV.AUTO_OUTREACH_ENABLED || "0",
        WA_BLOCK_COOLDOWN_HOURS: '72',
        OUTREACH_AUTO_SEND: ENV.OUTREACH_AUTO_SEND || "0",
        B2B_COLD_OUTREACH_ENABLED: ENV.B2B_COLD_OUTREACH_ENABLED || "0",
        OUTREACH_ALLOW_LIST: ENV.OUTREACH_ALLOW_LIST || "",
        WHATSAPP_COOLDOWN_HOURS: ENV.WHATSAPP_COOLDOWN_HOURS || "",
        WHATSAPP_NO_CONTACT_DAYS: ENV.WHATSAPP_NO_CONTACT_DAYS || "7",
        WHATSAPP_PACER_ENABLED: ENV.WHATSAPP_PACER_ENABLED || "0",
        WHATSAPP_PROVIDER: ENV.WHATSAPP_PROVIDER || "klaviyo",
        KLAVIYO_WA_ENABLED: ENV.KLAVIYO_WA_ENABLED || "0",
        KLAVIYO_WA_FLOW_LIVE: ENV.KLAVIYO_WA_FLOW_LIVE || "0",
        AISENSY_ENABLED: ENV.AISENSY_ENABLED || "0",
        AI_CALLING_ENABLED: ENV.AI_CALLING_ENABLED || "0",
        AI_CALL_COLD_ENABLED: ENV.AI_CALL_COLD_ENABLED || "0",
        AI_CALL_WARM_ONLY: ENV.AI_CALL_WARM_ONLY || "0",
        AI_CALL_PUBLIC_LISTING_ENABLED: ENV.AI_CALL_PUBLIC_LISTING_ENABLED || "0",
        AI_CALL_PUBLIC_LISTING_ATTESTED: ENV.AI_CALL_PUBLIC_LISTING_ATTESTED || "0",
        AI_CALL_PUBLIC_DAILY_CAP: ENV.AI_CALL_PUBLIC_DAILY_CAP || "15",
        CALLER_ID: ENV.CALLER_ID || "",
        CALL_DISCLOSURE_TEXT: ENV.CALL_DISCLOSURE_TEXT || "",
        INDIAMART_WEBHOOK_SECRET: ENV.INDIAMART_WEBHOOK_SECRET || "",
        AUTO_AI_CALLING_ENABLED: ENV.AUTO_AI_CALLING_ENABLED || "0",
        AI_CALLING_KILL_SWITCH: ENV.AI_CALLING_KILL_SWITCH || "1",
        TRAI_PROMOTIONAL_CALLING_COMPLIANT: ENV.TRAI_PROMOTIONAL_CALLING_COMPLIANT || "0",
        TRAI_PROMOTIONAL_CALLER_ID: ENV.TRAI_PROMOTIONAL_CALLER_ID || "",
        TRAI_DLT_PE_ID: ENV.TRAI_DLT_PE_ID || "",
        TRAI_DLT_TELEMARKETER_ID: ENV.TRAI_DLT_TELEMARKETER_ID || "",
        TRAI_AUTODIALER_DECLARED: ENV.TRAI_AUTODIALER_DECLARED || "0",
        TRAI_AUTODIALER_DECLARATION_REF: ENV.TRAI_AUTODIALER_DECLARATION_REF || "",
        TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED: ENV.TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED || "0",
        TRAI_DCA_SCRUBBING_REF: ENV.TRAI_DCA_SCRUBBING_REF || "",
        TRAI_PROVIDER_APPROVAL_REF: ENV.TRAI_PROVIDER_APPROVAL_REF || "",
        TRAI_PROMOTIONAL_CALLING_COMPLIANT: ENV.TRAI_PROMOTIONAL_CALLING_COMPLIANT || "0",
        TRAI_PROMOTIONAL_CALLER_ID: ENV.TRAI_PROMOTIONAL_CALLER_ID || "",
        TRAI_DLT_PE_ID: ENV.TRAI_DLT_PE_ID || "",
        TRAI_DLT_TELEMARKETER_ID: ENV.TRAI_DLT_TELEMARKETER_ID || "",
        TRAI_AUTODIALER_DECLARED: ENV.TRAI_AUTODIALER_DECLARED || "0",
        TRAI_AUTODIALER_DECLARATION_REF: ENV.TRAI_AUTODIALER_DECLARATION_REF || "",
        TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED: ENV.TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED || "0",
        TRAI_DCA_SCRUBBING_REF: ENV.TRAI_DCA_SCRUBBING_REF || "",
        TRAI_PROVIDER_APPROVAL_REF: ENV.TRAI_PROVIDER_APPROVAL_REF || "",
        AI_CALL_CYCLE_MAX_DIALS: ownedCap("AI_CALL_CYCLE_MAX_DIALS"),
        AI_CALL_MAX_INFLIGHT: ownedCap("AI_CALL_MAX_INFLIGHT"),
        AI_CALL_GAP_MIN_SECONDS: '120',
        AI_CALL_GAP_MAX_SECONDS: '300',
        AI_CALL_CALLBACK_MIN_GAP_MIN: '45',
        WA_MAX_PER_HOUR: ownedCap("WA_MAX_PER_HOUR"),
        WA_DAILY_CAP: ownedCap("WA_DAILY_CAP"),
        AI_CALL_TICK_SECONDS: ENV.AI_CALL_TICK_SECONDS || "120",
      CALL_OPENER_VARIANTS_APPROVED: ENV.CALL_OPENER_VARIANTS_APPROVED || "e4_micro",
        CALL_OPENER_PRIMARY: ENV.CALL_OPENER_PRIMARY || "e4_micro",
        CALL_OPENER_PRIMARY_SHARE: ENV.CALL_OPENER_PRIMARY_SHARE || "1.00",
      CALL_VARIANT_EPSILON: ENV.CALL_VARIANT_EPSILON || "0.0",
        CALL_RECONCILER_MODE: "write",
        CALL_RECONCILER_STALE_MINUTES: "240",
        SENDER_EMAIL: ENV.SENDER_EMAIL || "connect@purepantryprovisions.com",
        SENDER_NAME: ENV.SENDER_NAME || "Hiten Jain | Pure Pantry Provisions",
        ZOHO_APP_PASSWORD: need("ZOHO_APP_PASSWORD"),
        CEREBRAS_API_KEY: need("CEREBRAS_API_KEY"),
        GOOGLE_MAPS_API_KEY: need("GOOGLE_MAPS_API_KEY"),
        EMAIL_SENDING_ENABLED: ENV.EMAIL_SENDING_ENABLED || "0",
      },
    },
    {
      name: "purity-beans",
      script: "node",
      args: "node_modules/next/dist/bin/next start -p 3001 -H 0.0.0.0",
      cwd: FRONTEND_DIR,
      autorestart: true,
      restart_delay: 3000,
      max_restarts: 20,
      env: {
        NODE_ENV: "production",
        API_ADMIN_SECRET: need("API_ADMIN_SECRET"),
      },
    },
    {
      name: "purity-tunnel",
      script: CLOUDFLARED,
      args: `tunnel --config ${process.env.CLOUDFLARED_CONFIG || path.join(process.env.USERPROFILE || process.env.HOME || "", ".cloudflared", "config.yml")} run purity-beans`,
      interpreter: "none",
      autorestart: true,
      restart_delay: 5000,
      max_restarts: 20,
    },
    {
      name: "purity-outreach-report-bridge",
      script: PYTHON,
      args: "report_bridge.py",
      cwd: BACKEND_DIR,
      interpreter: "none",
      autorestart: true,
      restart_delay: 2000,
      max_restarts: 50,
      min_uptime: 2000,
      env: {
        PYTHONUNBUFFERED: "1",
        REPORT_BRIDGE_PORT: "8010",
        BACKEND_API_BASE: "http://127.0.0.1:8003",
        OUTREACH_STATUS_API_TOKEN: need("API_ADMIN_SECRET"),
      },
    },
];

if (NURAVEDA_DIR) {
  apps.push(
    {
      name: "nuraveda-voice",
      script: "src/server.js",
      cwd: NURAVEDA_DIR,
      autorestart: true,
      restart_delay: 5000,
      max_restarts: 20,
      min_uptime: 5000,
      env: {
        NODE_ENV: "production",
        LIVEKIT_INIT_TIMEOUT_MS: "120000",
        // 16 Nov: Hiten (15 Nov 8:36 PM IST) wants AI calls at 3 at a time;
        // matches AI_CALL_MAX_INFLIGHT=3 in backend/config/outbound_limits.json.
        // Per-tick dispatch stays at the default 1 (max 3 in flight).
        SCHEDULER_MAX_INFLIGHT: "1",   // 27 Nov 2026 (Hiten): one call at a time; takes effect at the next nuraveda-voice restart
        DISPATCH_PAUSED_PROFILES: ENV.DISPATCH_PAUSED_PROFILES || "",
        TRAI_PROMOTIONAL_CALLING_COMPLIANT: ENV.TRAI_PROMOTIONAL_CALLING_COMPLIANT || "0",
        TRAI_DLT_PE_ID: ENV.TRAI_DLT_PE_ID || "",
        TRAI_DLT_TELEMARKETER_ID: ENV.TRAI_DLT_TELEMARKETER_ID || "",
        TRAI_PROMOTIONAL_CALLER_ID: ENV.TRAI_PROMOTIONAL_CALLER_ID || "",
        TRAI_AUTODIALER_DECLARED: ENV.TRAI_AUTODIALER_DECLARED || "0",
        TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED: ENV.TRAI_DCA_PREFERENCE_SCRUBBING_VERIFIED || "0",
        RECORDING_BACKEND: ENV.RECORDING_BACKEND || "",
        RECORDING_BUCKET: ENV.RECORDING_BUCKET || "",
        RECORDING_PREFIX: ENV.RECORDING_PREFIX || "purity-b2b/",
        R2_ACCOUNT_ID: ENV.R2_ACCOUNT_ID || "",
        R2_ACCESS_KEY_ID: ENV.R2_ACCESS_KEY_ID || "",
        R2_SECRET_ACCESS_KEY: ENV.R2_SECRET_ACCESS_KEY || "",
        AWS_ACCESS_KEY_ID: ENV.AWS_ACCESS_KEY_ID || "",
        AWS_SECRET_ACCESS_KEY: ENV.AWS_SECRET_ACCESS_KEY || "",
        AWS_REGION: ENV.AWS_REGION || "",
        GOOGLE_APPLICATION_CREDENTIALS_JSON: ENV.GOOGLE_APPLICATION_CREDENTIALS_JSON || "",
      },
    },
    {
      name: "nuraveda-voice-agent",
      script: "src/livekit-agent.js",
      args: "start",
      cwd: NURAVEDA_DIR,
      autorestart: true,
      restart_delay: 5000,
      max_restarts: 20,
      min_uptime: 5000,
      env: {
        NODE_ENV: "production",
        LIVEKIT_INIT_TIMEOUT_MS: "120000",
        TTS_PACE: ENV.TTS_PACE || "0.98",
        TTS_TEMPERATURE: ENV.TTS_TEMPERATURE || "0.6",
        TTS_STREAMING: ENV.TTS_STREAMING || "0",
        RECORDING_BACKEND: ENV.RECORDING_BACKEND || "",
        RECORDING_BUCKET: ENV.RECORDING_BUCKET || "",
        RECORDING_PREFIX: ENV.RECORDING_PREFIX || "purity-b2b/",
        GREETING_DELAY_MS: ENV.GREETING_DELAY_MS || "0",
        ENDPOINTING_MIN_MS: ENV.ENDPOINTING_MIN_MS || "600",
        ENDPOINTING_MAX_MS: ENV.ENDPOINTING_MAX_MS || "1800",
        VAD_MIN_SILENCE_MS: ENV.VAD_MIN_SILENCE_MS || "200",
        MIN_INTERRUPTION_MS: ENV.MIN_INTERRUPTION_MS || "300",
        MIN_INTERRUPTION_WORDS: ENV.MIN_INTERRUPTION_WORDS || "0",
        AEC_WARMUP_MS: ENV.AEC_WARMUP_MS || "1000",
        MAX_AGENT_RESPONSE_WORDS: ENV.MAX_AGENT_RESPONSE_WORDS || "15",
      },
    }
  );
}

const CART_RECOVERY_DIR = path.resolve(ROOT, "..", "abandoned_cart");
if (fs.existsSync(path.join(CART_RECOVERY_DIR, "sarvam_cart_recovery.py"))) {
  apps.push({
    name: "purity-cart-recovery",
    script: "sarvam_cart_recovery.py",
    args: "--daemon --interval 900",
    cwd: CART_RECOVERY_DIR,
    interpreter: PYTHON,
    autorestart: true,
    restart_delay: 10000,
    max_restarts: 30,
    min_uptime: 5000,
    env: {
      PYTHONUNBUFFERED: "1",
    },
  });
}

if (fs.existsSync(path.join(CART_RECOVERY_DIR, "sarvam_cod_verifier.py"))) {
  apps.push({
    name: "purity-cod-verifier",
    script: "sarvam_cod_verifier.py",
    args: "--daemon --interval 900",
    cwd: CART_RECOVERY_DIR,
    interpreter: PYTHON,
    autorestart: true,
    restart_delay: 10000,
    max_restarts: 30,
    min_uptime: 5000,
    env: {
      PYTHONUNBUFFERED: "1",
    },
  });
}

module.exports = { apps };


