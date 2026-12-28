// Reloj externo de la ingesta: pide a GitHub que ejecute ingest.yml (diseño §13).
const DISPATCH_URL =
  "https://api.github.com/repos/gitdeandres/combus-cl/actions/workflows/ingest.yml/dispatches";

export default {
  async scheduled(_controller, env) {
    const response = await fetch(DISPATCH_URL, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "combus-scheduler",
      },
      // `automated` hace que la corrida respete la variable INGEST_ENABLED.
      body: JSON.stringify({ ref: "main", inputs: { automated: "true" } }),
    });

    if (!response.ok) {
      // Lanzar deja la ejecución marcada como fallida en el panel de Cloudflare.
      throw new Error(`GitHub respondió ${response.status}: ${await response.text()}`);
    }
  },
};
