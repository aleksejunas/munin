// Runs the Omarchy plugin marketplace's Automated Security Baseline against
// a commit of this repository, the way a submission or update would, and
// fails unless the outcome is "passed" with nothing for a maintainer to
// review.
//
//   MUNIN=<this checkout> GITHUB_TOKEN=... \
//     node tests/marketplace_baseline.mjs <marketplace checkout> <owner/repo> <commit>
//
// Two shims let it run while the repository is private: the repository is
// reported as public, and file contents come from the local checkout at the
// same commit instead of raw.githubusercontent.com. Everything else (the
// commit, its tree, the scan itself) is the marketplace's own code.
import { execFileSync } from "node:child_process";

const [marketplace, repo, sha] = process.argv.slice(2);
const checkout = process.env.MUNIN;
const { runSecurityBaseline } = await import(`${marketplace}/scripts/security-baseline-scanner.mjs`);
const { verifiedPublicationDisposition } = await import(`${marketplace}/scripts/security-baseline-policy.mjs`);

const show = (path) => execFileSync("git", ["-C", checkout, "show", `${sha}:${path}`]);

const fetchImpl = async (url, init) => {
  const u = new URL(url);
  if (u.hostname === "raw.githubusercontent.com") {
    const [, , , ref, ...rest] = u.pathname.split("/");
    if (ref !== sha) return new Response("", { status: 404 });
    try {
      return new Response(show(decodeURIComponent(rest.join("/"))), { status: 200 });
    } catch {
      return new Response("", { status: 404 });
    }
  }
  const res = await fetch(url, init);
  if (u.pathname === `/repos/${repo}` && res.ok) {
    const body = await res.json();
    return new Response(JSON.stringify({ ...body, private: false }), { status: res.status, headers: res.headers });
  }
  return res;
};

const manifest = JSON.parse(show("manifest.json"));
const entryPoints = Object.values(manifest.entryPoints);
const result = await runSecurityBaseline(`https://github.com/${repo}`, sha, {
  fetchImpl,
  token: process.env.GITHUB_TOKEN,
  requiredPaths: entryPoints,
  listedPlugins: [{ pluginId: manifest.id, manifestPathHint: "manifest.json", entryPoints }],
});
const disposition = verifiedPublicationDisposition(result);
console.log(JSON.stringify({ outcome: result.outcome, disposition, findings: result.findings, capabilities: result.capabilities }, null, 2));
if (result.outcome !== "passed" || disposition !== "clear") process.exit(1);
