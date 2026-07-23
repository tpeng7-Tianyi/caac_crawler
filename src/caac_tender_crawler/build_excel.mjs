import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const [, , inputPath, outputPath, qaDir] = process.argv;
if (!inputPath || !outputPath) {
  throw new Error("Usage: build_excel.mjs <payload.json> <output.xlsx> [qa_dir]");
}

const payload = JSON.parse(await fs.readFile(inputPath, "utf8"));
const records = payload.records ?? [];
const stats = payload.stats ?? {};
const errors = payload.errors ?? [];
const keywords = payload.keywords ?? [];
const workbook = Workbook.create();

const COLORS = {
  navy: "#123B5D",
  blue: "#1F6E8C",
  teal: "#2E8B8B",
  pale: "#EAF3F7",
  paleGreen: "#E7F4EE",
  paleRed: "#FDECEC",
  gray: "#5B6573",
  lightGray: "#DCE3E8",
  highlightStrong: "#F4B183",
  highlightText: "#7F6000",
  white: "#FFFFFF",
};

const calculatedCounts = new Map(keywords.map((keyword) => [keyword, 0]));
for (const record of records) {
  for (const keyword of new Set(record.matched_keywords ?? [])) {
    if (calculatedCounts.has(keyword)) {
      calculatedCounts.set(keyword, calculatedCounts.get(keyword) + 1);
    }
  }
}
const sourceCounts = stats.keyword_counts ?? Object.fromEntries(calculatedCounts);
const keywordCount = (keyword) => Number(sourceCounts[keyword] ?? calculatedCounts.get(keyword) ?? 0);
// “民航”和“机场”都是站点中的宽泛词，不参与主要命中排序，避免整张工作表失去区分度。
const majorKeywords = keywords
  .filter((keyword) => !["民航", "机场"].includes(keyword) && keywordCount(keyword) > 0)
  .sort((left, right) => keywordCount(right) - keywordCount(left) || keywords.indexOf(left) - keywords.indexOf(right))
  .slice(0, 6);
const specificMajorKeywords = new Set(majorKeywords);

const toDate = (value) => {
  if (!value || typeof value !== "string") return null;
  const match = value.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})/);
  if (!match) return value;
  const [, year, month, day, hour, minute, second] = match.map(Number);
  // Excel 需要可排序的日期值，同时保持站点给出的北京时间墙上时间不发生时区偏移。
  const date = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
  return Number.isNaN(date.getTime()) ? value : date;
};

const styleTitle = (range) => {
  range.format = {
    fill: COLORS.navy,
    font: { bold: true, color: COLORS.white, size: 18 },
    verticalAlignment: "center",
  };
  range.format.rowHeight = 34;
};

const styleSubtitle = (range) => {
  range.format = {
    fill: COLORS.pale,
    font: { color: COLORS.gray, size: 10 },
    verticalAlignment: "center",
    wrapText: true,
  };
  range.format.rowHeight = 30;
};

const styleHeader = (range) => {
  range.format = {
    fill: COLORS.blue,
    font: { bold: true, color: COLORS.white },
    horizontalAlignment: "center",
    verticalAlignment: "center",
    wrapText: true,
    borders: { preset: "outside", style: "thin", color: COLORS.navy },
  };
  range.format.rowHeight = 28;
};

const resultsSheet = workbook.worksheets.add("匹配结果");
resultsSheet.showGridLines = false;
resultsSheet.mergeCells("A1:S1");
resultsSheet.getRange("A1").values = [["民航招标公告关键词匹配结果"]];
styleTitle(resultsSheet.getRange("A1:S1"));
resultsSheet.mergeCells("A2:S2");
resultsSheet.getRange("A2").values = [[
  `来源：${payload.source_url}　|　范围：${stats.scope_label ?? ""}　|　生成时间：${stats.finished_at ?? ""}　|　扫描 ${stats.scanned ?? 0} 条，匹配 ${stats.matched ?? 0} 条`,
]];
styleSubtitle(resultsSheet.getRange("A2:S2"));
resultsSheet.mergeCells("A3:S3");
resultsSheet.getRange("A3").values = [[
  `高亮说明：橙色＝具体主要命中；宽泛词“机场”和“民航”不参与高亮。当前主要命中：${majorKeywords.join("、") || "无"}`,
]];
resultsSheet.getRange("A3:S3").format = {
  fill: COLORS.pale,
  font: { color: COLORS.highlightText, size: 10 },
  verticalAlignment: "center",
  wrapText: true,
};
resultsSheet.getRange("A3:P3").format.rowHeight = 24;

const resultHeaders = [
  "序号", "来源", "公告ID", "发布时间", "公告类型", "公告标题", "项目名称", "项目类型", "所属地区",
  "项目业主", "招标人", "资金来源", "命中关键词", "命中字段", "命中片段", "相关性证据",
  "主链接", "备用链接", "抓取时间",
];
resultsSheet.getRange("A4:S4").values = [resultHeaders];
styleHeader(resultsSheet.getRange("A4:S4"));

if (records.length > 0) {
  const rows = records.map((record, index) => [
    index + 1,
    record.source === "zhaobiao" ? "中国招标网" : "CAAC",
    record.announcement_id ?? "",
    toDate(record.announce_time),
    record.announcement_type ?? "",
    record.title ?? "",
    record.project_name ?? "",
    record.project_type ?? "",
    record.region ?? "",
    record.owner_name ?? "",
    record.tender_name ?? "",
    record.funds_source ?? "",
    (record.matched_keywords ?? []).join("；"),
    (record.matched_fields ?? []).join("；"),
    (record.match_snippets ?? []).join("\n"),
    (record.relevance_reasons ?? []).join("\n"),
    record.primary_url || record.detail_url || "",
    (record.alternate_urls ?? []).join("\n"),
    toDate(record.fetched_at),
  ]);
  const lastRow = 4 + rows.length;
  resultsSheet.getRange(`A5:S${lastRow}`).values = rows;
  resultsSheet.getRange(`A5:S${lastRow}`).format = {
    verticalAlignment: "top",
    borders: {
      insideHorizontal: { style: "thin", color: COLORS.lightGray },
      bottom: { style: "thin", color: COLORS.lightGray },
    },
  };
  resultsSheet.getRange(`A5:A${lastRow}`).format.horizontalAlignment = "center";
  resultsSheet.getRange(`B5:E${lastRow}`).format.horizontalAlignment = "center";
  resultsSheet.getRange(`H5:I${lastRow}`).format.horizontalAlignment = "center";
  resultsSheet.getRange(`D5:D${lastRow}`).format.numberFormat = "yyyy-mm-dd hh:mm:ss";
  resultsSheet.getRange(`S5:S${lastRow}`).format.numberFormat = "yyyy-mm-dd hh:mm:ss";
  resultsSheet.getRange(`F5:G${lastRow}`).format.wrapText = true;
  resultsSheet.getRange(`J5:P${lastRow}`).format.wrapText = true;
  resultsSheet.getRange(`Q5:R${lastRow}`).format = { font: { color: "#0563C1" }, wrapText: true };
  resultsSheet.getRange(`A5:S${lastRow}`).format.rowHeight = 96;
  const table = resultsSheet.tables.add(`A4:S${lastRow}`, true, "TenderResultsTable");
  table.style = "TableStyleMedium2";
  table.showFilterButton = true;
  records.forEach((record, index) => {
    const matched = new Set(record.matched_keywords ?? []);
    const hasSpecificMajor = [...specificMajorKeywords].some((keyword) => matched.has(keyword));
    if (!hasSpecificMajor) return;
    resultsSheet.getRange(`M${index + 5}`).format = {
      fill: COLORS.highlightStrong,
      font: { bold: true, color: COLORS.highlightText },
      wrapText: true,
    };
  });
}

const resultWidths = [7, 14, 30, 20, 12, 42, 38, 12, 12, 26, 26, 20, 24, 34, 56, 50, 45, 45, 20];
for (let index = 0; index < resultWidths.length; index += 1) {
  resultsSheet.getRangeByIndexes(0, index, Math.max(records.length + 4, 4), 1).format.columnWidth = resultWidths[index];
}
resultsSheet.freezePanes.freezeRows(4);

const summarySheet = workbook.worksheets.add("关键词汇总");
summarySheet.showGridLines = false;
summarySheet.mergeCells("A1:C1");
summarySheet.getRange("A1").values = [["关键词命中汇总"]];
styleTitle(summarySheet.getRange("A1:C1"));
summarySheet.mergeCells("A2:C2");
summarySheet.getRange("A2").values = [[
  `橙色＝具体主要命中；宽泛词“机场”和“民航”不参与高亮。当前主要命中：${majorKeywords.join("、") || "无"}`,
]];
summarySheet.getRange("A2:C2").format = {
  fill: COLORS.pale,
  font: { color: COLORS.highlightText, size: 10 },
  verticalAlignment: "center",
  wrapText: true,
};
summarySheet.getRange("A2:C2").format.rowHeight = 30;
summarySheet.getRange("A3:C3").values = [["关键词", "命中公告数", "占匹配公告比例"]];
styleHeader(summarySheet.getRange("A3:C3"));
if (keywords.length > 0) {
  const keywordEndRow = 3 + keywords.length;
  summarySheet.getRange(`A4:A${keywordEndRow}`).values = keywords.map((keyword) => [keyword]);
  summarySheet.getRange(`B4:B${keywordEndRow}`).values = keywords.map((keyword) => [
    keywordCount(keyword),
  ]);
  summarySheet.getRange("C4").formulas = [["=IF('运行摘要'!$B$6=0,0,B4/'运行摘要'!$B$6)"]];
  summarySheet.getRange(`C4:C${keywordEndRow}`).fillDown();
  summarySheet.getRange(`B4:B${keywordEndRow}`).format.numberFormat = "#,##0";
  summarySheet.getRange(`C4:C${keywordEndRow}`).format.numberFormat = "0.0%";
  summarySheet.getRange(`A4:C${keywordEndRow}`).format.borders = {
    insideHorizontal: { style: "thin", color: COLORS.lightGray },
    bottom: { style: "thin", color: COLORS.lightGray },
  };
  const keywordTable = summarySheet.tables.add(`A3:C${keywordEndRow}`, true, "KeywordSummaryTable");
  keywordTable.style = "TableStyleMedium4";
  keywords.forEach((keyword, index) => {
    const isSpecificMajor = specificMajorKeywords.has(keyword);
    if (!isSpecificMajor) return;
    summarySheet.getRange(`A${index + 4}:C${index + 4}`).format = {
      fill: COLORS.highlightStrong,
      font: { bold: true, color: COLORS.highlightText },
    };
  });
}
const summaryMaxRow = Math.max(3 + keywords.length, 3);
summarySheet.getRangeByIndexes(0, 0, summaryMaxRow, 1).format.columnWidth = 30;
summarySheet.getRangeByIndexes(0, 1, summaryMaxRow, 2).format.columnWidth = 22;
summarySheet.freezePanes.freezeRows(3);

const runSheet = workbook.worksheets.add("运行摘要");
runSheet.showGridLines = false;
runSheet.mergeCells("A1:D1");
runSheet.getRange("A1").values = [["抓取运行摘要"]];
styleTitle(runSheet.getRange("A1:D1"));
runSheet.getRange("A3:B10").values = [
  ["指标", "数值"],
  ["抓取范围", stats.scope_label ?? ""],
  ["实际扫描公告数", stats.scanned ?? 0],
  ["匹配公告数", stats.matched ?? 0],
  ["本次联网抓取数", stats.fetched ?? 0],
  ["缓存复用数", stats.cached ?? 0],
  ["失败公告数", stats.failed ?? 0],
  ["接口返回范围总数", stats.site_total ?? 0],
];
styleHeader(runSheet.getRange("A3:B3"));
runSheet.getRange("A4:A10").format = { fill: COLORS.pale, font: { bold: true } };
runSheet.getRange("B4:B10").format.numberFormat = "#,##0";
runSheet.getRange("D3:E6").values = [
  ["运行信息", "内容"],
  ["开始时间", toDate(stats.started_at)],
  ["完成时间", toDate(stats.finished_at)],
  ["数据来源", payload.source_url ?? ""],
];
styleHeader(runSheet.getRange("D3:E3"));
runSheet.getRange("D4:D6").format = { fill: COLORS.pale, font: { bold: true } };
runSheet.getRange("E4:E5").format.numberFormat = "yyyy-mm-dd hh:mm:ss";
runSheet.getRange("E6").format = { font: { color: "#0563C1" }, wrapText: true };

runSheet.getRange("A12:C12").values = [["失败公告ID", "公告标题", "错误信息"]];
styleHeader(runSheet.getRange("A12:C12"));
if (errors.length > 0) {
  const errorRows = errors.map((error) => [error.id ?? "", error.title ?? "", error.error ?? ""]);
  const errorEndRow = 12 + errorRows.length;
  runSheet.getRange(`A13:C${errorEndRow}`).values = errorRows;
  runSheet.getRange(`A13:C${errorEndRow}`).format = {
    fill: COLORS.paleRed,
    wrapText: true,
    verticalAlignment: "top",
  };
} else {
  runSheet.getRange("A13:C13").values = [["无", "本次运行无失败记录", ""]];
  runSheet.getRange("A13:C13").format.fill = COLORS.paleGreen;
}
const runMaxRow = Math.max(13, 12 + errors.length);
runSheet.getRangeByIndexes(0, 0, runMaxRow, 1).format.columnWidth = 26;
runSheet.getRangeByIndexes(0, 1, runMaxRow, 1).format.columnWidth = 24;
runSheet.getRangeByIndexes(0, 2, runMaxRow, 1).format.columnWidth = 52;
runSheet.getRangeByIndexes(0, 3, runMaxRow, 1).format.columnWidth = 18;
runSheet.getRangeByIndexes(0, 4, runMaxRow, 1).format.columnWidth = 56;
runSheet.freezePanes.freezeRows(3);

const resultEnd = Math.max(5, 4 + records.length);
const inspect = await workbook.inspect({
  kind: "table",
  range: `匹配结果!A1:P${Math.min(resultEnd, 12)}`,
  include: "values,formulas",
  tableMaxRows: 12,
  tableMaxCols: 16,
  maxChars: 8000,
});
const formulaErrors = await workbook.inspect({
  kind: "match",
  searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A",
  options: { useRegex: true, maxResults: 100 },
  summary: "final formula error scan",
  maxChars: 3000,
});

const previews = [];
if (qaDir) {
  await fs.mkdir(qaDir, { recursive: true });
  for (const [sheetName, range] of [
    ["匹配结果", `A1:P${Math.min(resultEnd, 10)}`],
    ["关键词汇总", `A1:C${Math.min(3 + keywords.length, 18)}`],
    ["运行摘要", "A1:E14"],
  ]) {
    const blob = await workbook.render({ sheetName, range, scale: 1, format: "png" });
    const fileName = `${sheetName}.png`;
    await fs.writeFile(path.join(qaDir, fileName), new Uint8Array(await blob.arrayBuffer()));
    previews.push(path.join(qaDir, fileName));
  }
}

await fs.mkdir(path.dirname(outputPath), { recursive: true });
const output = await SpreadsheetFile.exportXlsx(workbook);
await output.save(outputPath);
console.log(JSON.stringify({
  output: outputPath,
  records: records.length,
  inspect_chars: inspect.ndjson?.length ?? 0,
  formula_error_scan: formulaErrors.ndjson ?? "",
  previews,
}));
