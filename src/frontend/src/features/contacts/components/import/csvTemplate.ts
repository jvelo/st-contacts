/**
 * A CSV file to fill in a spreadsheet: a header row and example rows.
 *
 * The file starts with a byte order mark, so that Excel reads it as UTF-8.
 * The French and Dutch templates use ";" as the separator. The English
 * template uses ",".
 */

export type CsvSeparator = "," | ";";

const quote = (cell: string, separator: CsvSeparator) =>
  /["\r\n]/.test(cell) || cell.includes(separator) ? `"${cell.replaceAll('"', '""')}"` : cell;

export const buildCsv = (rows: string[][], separator: CsvSeparator) =>
  "\uFEFF" +
  rows.map((row) => row.map((cell) => quote(cell, separator)).join(separator)).join("\r\n") +
  "\r\n";

export const downloadCsv = (content: string, filename: string) => {
  const url = URL.createObjectURL(new Blob([content], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url));
};
