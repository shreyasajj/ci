import { expect, test } from "vitest";

import { initials } from "../../src/text.js";

test("initials", () => {
  expect(initials("ada king lovelace")).toBe("AKL");
});
