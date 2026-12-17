// Prints docs/user-guide/guide.html to PDF with system Chrome:  node scripts/make_guide.mjs
import { launch, here } from "../e2e/lib.mjs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
const dir = join(here, "..", "docs", "user-guide");
const b = await launch();
const p = await b.newPage();
await p.goto(pathToFileURL(join(dir, "guide.html")).href, { waitUntil: "networkidle" });
const foot = `<div style="font:8px Segoe UI,Arial;color:#776d64;width:100%;padding:0 16mm;display:flex;justify-content:space-between"><span>AI Ayurveda Consultation: User Guide</span><span class="pageNumber"></span></div>`;
await p.pdf({ path: join(dir, "AI-Ayurveda-Consultation-User-Guide.pdf"), format: "A4", printBackground: true, preferCSSPageSize: true,
  displayHeaderFooter: true, headerTemplate: "<span></span>", footerTemplate: foot, tagged: true, outline: true });
await b.close();
