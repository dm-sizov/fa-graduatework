import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { RU } from "../i18n/ru";
import {
  CSRF_TOKEN,
  MOCK_ME_LLM_ON,
  MOCK_OVERVIEW,
  MOCK_PATIENT_DETAIL,
  PATIENT_1,
  PATIENT_2,
  PATIENT_3,
  PROTOCOLS,
  asRequest,
  expectNoForbiddenUiJargon,
  getUrl,
  jsonResponse,
  renderApp,
} from "./fixtures/planFixtures";

describe("PatientsPage", () => {
  it("renders list, filters by status, searches with debounce, paginates by cursor, and handles empty and error+retry states", async () => {
    let failFirst = true;
    const requestedUrls: URL[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients") {
        requestedUrls.push(url);
        if (failFirst) {
          failFirst = false;
          return jsonResponse(
            { error: { code: "INTERNAL_ERROR", message: "db error" } },
            500,
          );
        }
        const status = url.searchParams.get("status");
        const search = url.searchParams.get("search");
        const cursor = url.searchParams.get("cursor");

        if (status === "paused" && !search) {
          return jsonResponse({ items: [PATIENT_2], next_cursor: null });
        }
        if (search === "НетТакого") {
          return jsonResponse({ items: [], next_cursor: null });
        }
        if (search === "Козл") {
          return jsonResponse({ items: [PATIENT_1], next_cursor: null });
        }
        if (cursor === "cur-2") {
          return jsonResponse({ items: [PATIENT_3], next_cursor: null });
        }
        return jsonResponse({
          items: [PATIENT_1, PATIENT_2],
          next_cursor: "cur-2",
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients");

    expect(
      await screen.findByText(RU.patients.loadError, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.queryByText("db error")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: RU.common.retry }));

    const table = await screen.findByRole("table");
    expect(within(table).getByText(PATIENT_1.display_name)).toBeInTheDocument();
    expect(within(table).getByText("86%")).toBeInTheDocument();
    expect(within(table).getByText(PATIENT_2.display_name)).toBeInTheDocument();
    expect(screen.queryByText(PATIENT_1.pseudo_id)).not.toBeInTheDocument();
    expect(screen.queryByText(/pseudo-1111/)).not.toBeInTheDocument();
    expectNoForbiddenUiJargon(document.body.textContent);

    await user.click(screen.getByRole("button", { name: RU.common.loadMore }));
    expect(
      await within(table).findByText(PATIENT_3.display_name),
    ).toBeInTheDocument();
    expect(
      requestedUrls.some((u) => u.searchParams.get("cursor") === "cur-2"),
    ).toBe(true);

    await user.selectOptions(
      screen.getByLabelText(RU.patients.statusFilterLabel),
      "paused",
    );
    await waitFor(() => {
      expect(
        requestedUrls.some((u) => u.searchParams.get("status") === "paused"),
      ).toBe(true);
    });
    const filteredTable = await screen.findByRole("table");
    expect(
      within(filteredTable).queryByText(PATIENT_1.display_name),
    ).not.toBeInTheDocument();
    expect(
      within(filteredTable).getByText(PATIENT_2.display_name),
    ).toBeInTheDocument();

    await user.selectOptions(
      screen.getByLabelText(RU.patients.statusFilterLabel),
      "all",
    );
    const searchInput = screen.getByLabelText(RU.patients.searchLabel);
    await user.type(searchInput, "Козл");

    await waitFor(
      () => {
        expect(
          requestedUrls.some((u) => u.searchParams.get("search") === "Козл"),
        ).toBe(true);
      },
      { timeout: 3000 },
    );
    expect(
      await within(screen.getByRole("table")).findByText(PATIENT_1.display_name),
    ).toBeInTheDocument();

    await user.clear(searchInput);
    await user.type(searchInput, "НетТакого");
    expect(
      await screen.findByText(RU.patients.emptyTitle, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
  });
});

describe("CreatePatientModal", () => {
  it("loads 3 illustrative protocols, validates empty form, submits with CSRF, shows one-time invite URL, and handles clipboard success and denied fallback", async () => {
    const postRequests: Array<{ request: Request; body: unknown }> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients" && request.method === "GET") {
        return jsonResponse({ items: [PATIENT_1], next_cursor: null });
      }
      if (url.pathname === "/api/v1/protocols" && request.method === "GET") {
        return jsonResponse({ items: PROTOCOLS });
      }
      if (url.pathname === "/api/v1/patients" && request.method === "POST") {
        const parsedBody: unknown = await request.clone().json();
        postRequests.push({ request, body: parsedBody });
        return jsonResponse(
          {
            patient: {
              ...PATIENT_1,
              id: "pat-new",
              display_name: "Тимофеев В.О.",
              status: "invited",
            },
            invite_url: "https://t.me/adherence_demo_bot?start=inv_onetime999",
            plan: MOCK_PATIENT_DETAIL.active_plan,
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients");

    await screen.findByRole("table");
    await user.click(
      screen.getByRole("button", { name: RU.patients.newPatient }),
    );

    const dialog = screen.getByRole("dialog");
    const protocolSelect = within(dialog).getByLabelText(
      RU.patients.protocolLabel,
    );
    await waitFor(() => {
      expect(within(protocolSelect).getAllByRole("option")).toHaveLength(4);
    });
    expect(
      within(protocolSelect).getByText(/Послеоперационное наблюдение/),
    ).toBeInTheDocument();
    expect(
      within(protocolSelect).getByText(/Контроль артериальной гипертензии/),
    ).toBeInTheDocument();
    expect(
      within(protocolSelect).getByText(/Курс антибактериальной терапии/),
    ).toBeInTheDocument();

    await user.click(
      within(dialog).getByRole("button", { name: RU.patients.createSubmit }),
    );
    expect(
      within(dialog).getByText(RU.patients.displayNameRequired),
    ).toBeInTheDocument();
    expect(postRequests).toHaveLength(0);

    await user.click(
      within(dialog).getByLabelText(RU.patients.quietHoursToggle),
    );
    const quietStartInput = within(dialog).getByLabelText(
      RU.patients.quietHoursStartLabel,
    );
    const quietEndInput = within(dialog).getByLabelText(
      RU.patients.quietHoursEndLabel,
    );
    await user.clear(quietEndInput);
    await user.type(quietEndInput, "22:00");
    expect(quietStartInput).toHaveValue("22:00");
    expect(quietEndInput).toHaveValue("22:00");
    await user.click(
      within(dialog).getByRole("button", { name: RU.patients.createSubmit }),
    );
    expect(
      within(dialog).getByText(RU.editPatient.quietHoursSameError),
    ).toBeInTheDocument();
    expect(postRequests).toHaveLength(0);

    await user.click(
      within(dialog).getByLabelText(RU.patients.quietHoursToggle),
    );

    await user.type(
      within(dialog).getByLabelText(RU.patients.displayNameLabel),
      "Тимофеев В.О.",
    );
    await user.selectOptions(protocolSelect, "tpl-1");
    expect(
      within(dialog).getByText(RU.patients.protocolIllustrativeNote),
    ).toBeInTheDocument();

    await user.click(
      within(dialog).getByRole("button", { name: RU.patients.createSubmit }),
    );

    const inviteInput = await within(dialog).findByLabelText(
      RU.patients.inviteUrlLabel,
    );
    expect(inviteInput).toHaveValue(
      "https://t.me/adherence_demo_bot?start=inv_onetime999",
    );
    expect(postRequests).toHaveLength(1);
    expect(postRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(postRequests[0]?.body).toEqual({
      display_name: "Тимофеев В.О.",
      timezone: "Europe/Moscow",
      template_id: "tpl-1",
      quiet_hours: null,
    });

    const writeTextMock = vi.fn().mockResolvedValueOnce(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: writeTextMock },
    });

    await user.click(
      within(dialog).getByRole("button", { name: RU.common.copy }),
    );
    expect(
      await within(dialog).findByRole("button", { name: RU.common.copied }),
    ).toBeInTheDocument();
    expect(writeTextMock).toHaveBeenCalledWith(
      "https://t.me/adherence_demo_bot?start=inv_onetime999",
    );

    writeTextMock.mockRejectedValueOnce(new Error("Clipboard denied"));
    await user.click(
      within(dialog).getByRole("button", { name: RU.common.copied }),
    );
    expect(
      await within(dialog).findByText(RU.common.copyError),
    ).toBeInTheDocument();
  });
});
