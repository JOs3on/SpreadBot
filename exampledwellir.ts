const API_KEY = "ede08d47-880f-447d-b8b3-5cea70e04d52";
const INFO_URL =
  `https://api-hyperliquid-mainnet-info.n.dwellir.com/${API_KEY}/info`;

type MetaResponse = {
  universe: Array<{
    name: string;
    szDecimals: number;
    maxLeverage: number;
    marginTableId: number;
    onlyIsolated?: boolean;
    isDelisted?: boolean;
  }>;
};

async function getMeta(): Promise<MetaResponse> {
  const res = await fetch(INFO_URL, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ type: "meta" }),
  });

  if (!res.ok) {
    throw new Error(`Meta request failed: ${res.status} ${res.statusText}`);
  }
  return res.json();
}

async function getPerpFor(symbol: string) {
  const meta = await getMeta();
  const m = meta.universe.find(x => x.name === symbol);
  if (!m) {
    throw new Error(`Perp ${symbol} not found in universe`);
  }
  return m;
}

(async () => {
  const paxg = await getPerpFor("PAXG");
  const xaut = await getPerpFor("XAUT");

  console.log("PAXG:", paxg);
  console.log("XAUT:", xaut);
})();