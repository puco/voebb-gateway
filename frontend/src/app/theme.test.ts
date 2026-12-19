import { toggledTheme } from "./theme";

describe("theme toggle", () => {
  it("switches to the opposite of what shows, back to system when the system agrees", () => {
    expect(toggledTheme("system", false)).toBe("dark");
    expect(toggledTheme("dark", false)).toBe("system");
    expect(toggledTheme("system", true)).toBe("light");
    expect(toggledTheme("light", true)).toBe("system");
    expect(toggledTheme("light", false)).toBe("dark");
  });
});
