import assert from "node:assert/strict";
import test from "node:test";
import { settingsPageTitle } from "../src/navigation.ts";
import {
  buildProactivePolicyInput,
  timeInputValue,
  timePayloadValue,
} from "../src/proactive.ts";
import type { ProactivePolicyView } from "../src/proactive.ts";

test("timeInputValue trims seconds for time inputs", () => {
  assert.equal(timeInputValue("08:00:00"), "08:00");
  assert.equal(timeInputValue("20:30:00"), "20:30");
  assert.equal(timeInputValue("08:00"), "08:00");
});

test("timePayloadValue keeps HH:MM values", () => {
  assert.equal(timePayloadValue("08:00"), "08:00");
  assert.equal(timePayloadValue("20:30:00"), "20:30");
});

test("buildProactivePolicyInput excludes version and sends expected_version", () => {
  const view: ProactivePolicyView = {
    enabled: true,
    briefings: {
      morning_enabled: true,
      morning_time: "08:00:00",
      evening_enabled: false,
      evening_time: "20:30:00",
      sources: ["calendar", "weather"],
      daily_cap: 2,
      cooldown_minutes: 60,
      channel: "push",
      consent: true,
      opt_out: false,
    },
    categories: {
      schedule: {
        enabled: true,
        daily_cap: 3,
        cooldown_minutes: 60,
        channel: "inbox",
        consent: true,
        opt_out: false,
      },
      interest: {
        enabled: false,
        daily_cap: 2,
        cooldown_minutes: 120,
        channel: "push",
        consent: false,
        opt_out: true,
      },
      greeting: {
        enabled: true,
        daily_cap: 1,
        cooldown_minutes: 240,
        channel: "inbox",
        consent: true,
        opt_out: false,
      },
      suggestion: {
        enabled: true,
        daily_cap: 2,
        cooldown_minutes: 90,
        channel: "push",
        consent: true,
        opt_out: false,
      },
    },
    daily_cap: 5,
    recent_activity_minutes: 30,
    max_lateness_minutes: 60,
    version: 7,
  };

  const input = buildProactivePolicyInput(view);

  assert.equal("version" in input, false);
  assert.equal(input.expected_version, 7);
  assert.equal(input.enabled, true);
  assert.equal(input.briefings.morning_time, "08:00");
  assert.equal(input.briefings.evening_time, "20:30");
  assert.deepEqual(input.briefings.sources, ["calendar", "weather"]);
  assert.deepEqual(input.categories, view.categories);
  assert.equal(input.daily_cap, 5);
  assert.equal(input.recent_activity_minutes, 30);
  assert.equal(input.max_lateness_minutes, 60);
  assert.notEqual(input.briefings, view.briefings);
  assert.notEqual(input.briefings.sources, view.briefings.sources);
  assert.notEqual(input.categories, view.categories);
  assert.notEqual(input.categories.schedule, view.categories.schedule);
});

test("settingsPageTitle resolves the automation settings page", () => {
  assert.equal(settingsPageTitle("/settings/automation"), "자동화");
});
