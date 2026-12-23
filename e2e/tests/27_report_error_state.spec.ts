import { captureViewport, expect, test } from "../support/fixtures";

for (const theme of ["light", "dark"]) {
  for (const viewport of [
    { width: 390, height: 844 },
    { width: 1440, height: 900 },
  ]) {
    test(`an unknown run explains itself and shows no empty report at ${viewport.width}px in ${theme}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.addInitScript(
        (mode) => localStorage.setItem("cosci-theme", mode),
        theme,
      );
      await page.goto("/runs/no-such-run/details");
      await expect(
        page.getByRole("heading", { name: "Run not found" }),
      ).toBeVisible();
      await expect(page.getByRole("link", { name: "Go to home" })).toHaveAttribute(
        "href",
        "/",
      );
      await expect(
        page.getByRole("link", { name: /Goal Details|Details/ }),
      ).toHaveCount(0);
      await expect(page.getByText("Run Specifications")).toHaveCount(0);
      await expect(page.getByText("Loading…")).toHaveCount(0);
      await captureViewport(page, {
        ...viewport,
        name: `report-error-${viewport.width}-${theme}.png`,
      });
    });
  }
}
