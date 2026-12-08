import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";

import { mockApi, renderScreen, telegram } from "../test/helpers";
import { ReportScreen } from "./ReportScreen";
import { ReportsScreen } from "./ReportsScreen";

beforeEach(() => {
  telegram();
});

const report = {
  id: 3,
  window_start: "2026-11-13T18:00:00+00:00",
  window_end: "2026-11-14T18:00:00+00:00",
  created_at: "2026-11-14T18:00:05+00:00",
  text: "",
  item_ids: [11, 12],
};

test("ReportsScreen lists days", async () => {
  const user = userEvent.setup();
  mockApi({ "GET /reports?offset=0&limit=60": { reports: [report], total: 1 } });
  renderScreen(<ReportsScreen />, { name: "reports" });
  await user.click(await screen.findByRole("button", { name: /14 ноября, суббота/ }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"report","id":3}');
});

test("ReportScreen number opens item", async () => {
  const user = userEvent.setup();
  mockApi({ "GET /reports/3": { ...report, text: "<b>Итог дня</b>\n1. пункт\n2. пункт" } });
  renderScreen(<ReportScreen id={3} />, { name: "report", id: 3 });
  expect(await screen.findByText("Итог дня", { selector: "b" })).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Пункт 2" }));
  expect(screen.getByTestId("route")).toHaveTextContent('{"name":"item","id":12}');
});

test("ReportsScreen names weekly summaries by week", async () => {
  mockApi({
    "GET /reports?offset=0&limit=60": {
      reports: [
        {
          ...report,
          id: 4,
          kind: "weekly",
          // как в жизни: воскресенье 20:00 по Москве, окно — неделя до этого
          window_start: "2026-11-08T17:00:00+00:00",
          window_end: "2026-11-15T17:00:00+00:00",
        },
        report,
      ],
      total: 2,
    },
  });
  renderScreen(<ReportsScreen />, { name: "reports" });
  expect(await screen.findByRole("button", { name: /Неделя 9–15 ноября/ })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Итоги и сводки · 2" })).toBeInTheDocument();
});
