import { describe, expect, it } from "vitest";
import { buildCsv } from "../components/import/csvTemplate";

describe("buildCsv", () => {
  it("starts with a byte order mark and ends lines with CRLF", () => {
    expect(buildCsv([["Prénom", "Nom"]], ";")).toBe("﻿Prénom;Nom\r\n");
  });

  it("quotes a cell with the separator or a quote", () => {
    expect(buildCsv([["1 place, Brigny", 'a "b"', "x;y"]], ",")).toBe(
      '﻿"1 place, Brigny","a ""b""",x;y\r\n',
    );
  });
});
