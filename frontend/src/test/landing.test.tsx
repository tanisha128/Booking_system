import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { fakeApi, renderApp } from "./fakeApi";

describe("the front page", () => {
  it("steps through the features with the arrows", async () => {
    fakeApi({});
    renderApp("/", { token: null });

    const previous = await screen.findByRole("button", {
      name: "Previous feature",
    });
    const next = screen.getByRole("button", { name: "Next feature" });
    expect(previous).toBeDisabled();
    expect(screen.getByText(/Every call is picked up/)).toBeInTheDocument();

    await userEvent.click(next);
    expect(screen.getByText(/It asks only what it needs/)).toBeInTheDocument();
    await userEvent.click(next);
    await userEvent.click(next);
    expect(screen.getByText(/Tricky calls are passed on/)).toBeInTheDocument();
    expect(next).toBeDisabled();
  });

  it("keeps cards that have appeared on screen while they slide", async () => {
    // A browser with motion on, where everything watched is already on screen.
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(pointer: fine)",
    }));
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(private readonly report: IntersectionObserverCallback) {}
        observe(target: Element) {
          this.report(
            [{ target, isIntersecting: true } as IntersectionObserverEntry],
            this as unknown as IntersectionObserver,
          );
        }
        unobserve() {}
        disconnect() {}
      },
    );
    fakeApi({});
    renderApp("/", { token: null });

    const cards = (
      await screen.findByRole("list", { name: "Features" })
    ).querySelectorAll<HTMLElement>(":scope > li");
    expect([...cards].every((card) => "shown" in card.dataset)).toBe(true);

    await userEvent.click(screen.getByRole("button", { name: "Next feature" }));
    await userEvent.click(
      screen.getByRole("button", { name: "Previous feature" }),
    );

    // Sliding redraws the cards; they must stay shown, not fade out for good.
    expect([...cards].every((card) => "shown" in card.dataset)).toBe(true);
  });

  it("lists every feature and dashboard part as text, not only as pictures", async () => {
    fakeApi({});
    renderApp("/", { token: null });

    const features = await screen.findByRole("list", { name: "Features" });
    expect(features.querySelectorAll<HTMLElement>(":scope > li")).toHaveLength(
      4,
    );
    expect(
      screen.getByRole("heading", { name: "Calls you can replay" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Built for busy front desks" }),
    ).toBeInTheDocument();
  });
  it("tells the life of a call step by step, ending on the calendar", async () => {
    fakeApi({});
    renderApp("/", { token: null });

    const story = await screen.findByRole("region", {
      name: "The life of a call",
    });
    const steps = within(story).getAllByRole("listitem");
    expect(steps.map((step) => step.querySelector("b")?.textContent)).toEqual([
      "The phone rings",
      "A warm hello",
      "The right service",
      "The right doctor",
      "A time that's free",
      "Booked",
      "On your calendar",
    ]);
    // Without motion the story shows its last step, every step done.
    expect(steps.at(-1)).toHaveAttribute("aria-current", "step");
  });

  it("explains the dashboard in words beside the picture", async () => {
    fakeApi({});
    renderApp("/", { token: null });

    expect(
      await screen.findByRole("heading", {
        name: "Everything lands in one dashboard",
      }),
    ).toBeInTheDocument();
  });

  it("says so when the greeting cannot play", async () => {
    // The test browser has no audio, like a browser that blocks sound.
    fakeApi({});
    renderApp("/", { token: null });

    // Quiet, the headline is her last line.
    expect(document.querySelector(".hero-speech")?.textContent).toBe(
      "“How can I help you today?”",
    );
    await userEvent.click(
      await screen.findByRole("button", { name: /Hear her speak/ }),
    );
    expect(
      await screen.findByRole("button", { name: /Sound could not play/ }),
    ).toBeInTheDocument();
  });

  it("shows the receptionist's photo and credits the photographer", async () => {
    fakeApi({});
    renderApp("/", { token: null });

    await screen.findByRole("button", { name: /Hear her speak/ });
    expect(document.querySelector(".portrait-photo")).toHaveAttribute(
      "src",
      "/hero/receptionist.webp",
    );
    expect(
      screen.getByRole("link", { name: "Lil K on Pexels" }),
    ).toHaveAttribute(
      "href",
      "https://www.pexels.com/photo/portrait-of-a-businesswoman-18165008/",
    );
  });
});
