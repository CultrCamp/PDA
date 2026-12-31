import assert from "node:assert/strict";
import test from "node:test";
import { navForRoute, parseAppRoute } from "../src/navigation.ts";

test("parseAppRoute resolves agentic task list and detail routes", () => {
  assert.deepEqual(parseAppRoute("/app/agentic-tasks"), { kind: "agentic-tasks" });
  assert.deepEqual(parseAppRoute("/app/agentic-tasks/job-1"), {
    kind: "agentic-task",
    taskId: "job-1",
  });
  assert.deepEqual(parseAppRoute("/app/agentic-tasks/job%201"), {
    kind: "agentic-task",
    taskId: "job 1",
  });
});

test("parseAppRoute guards malformed agentic task ids", () => {
  assert.deepEqual(parseAppRoute("/app/agentic-tasks/%E0%A4%A"), {
    kind: "agentic-task",
    taskId: "%E0%A4%A",
  });
  assert.deepEqual(parseAppRoute("/app/agentic-tasks/"), { kind: "agentic-tasks" });
  assert.deepEqual(parseAppRoute("/app/agentic-tasks/a/b"), { kind: "agentic-tasks" });
});

test("parseAppRoute resolves infra and incident routes", () => {
  assert.deepEqual(parseAppRoute("/app/infra"), { kind: "infra" });
  assert.deepEqual(parseAppRoute("/app/infra/incidents/inc-1"), {
    kind: "incident",
    incidentId: "inc-1",
  });
  assert.deepEqual(parseAppRoute("/app/infra/incidents/inc%202"), {
    kind: "incident",
    incidentId: "inc 2",
  });
  assert.deepEqual(parseAppRoute("/app/infra/incidents/%E0%A4%A"), {
    kind: "incident",
    incidentId: "%E0%A4%A",
  });
  assert.deepEqual(parseAppRoute("/app/infra/other"), { kind: "infra" });
  assert.deepEqual(parseAppRoute("/app/infra/incidents"), { kind: "infra" });
  assert.deepEqual(parseAppRoute("/app/infra/incidents/inc-1/logs"), { kind: "infra" });
});

test("parseAppRoute resolves infra target routes and guards malformed ids", () => {
  assert.deepEqual(parseAppRoute("/app/infra/targets/t-1"), {
    kind: "infra-target",
    targetId: "t-1",
  });
  assert.deepEqual(parseAppRoute("/app/infra/targets/t%202"), {
    kind: "infra-target",
    targetId: "t 2",
  });
  assert.deepEqual(parseAppRoute("/app/infra/targets/%E0%A4%A"), {
    kind: "infra-target",
    targetId: "%E0%A4%A",
  });
  assert.deepEqual(parseAppRoute("/app/infra/targets/"), { kind: "infra" });
  assert.deepEqual(parseAppRoute("/app/infra/targets/a/b"), { kind: "infra" });
  assert.deepEqual(parseAppRoute("/app/infra/targets"), { kind: "infra" });
});

test("navForRoute selects main and mobile navigation for new routes", () => {
  assert.deepEqual(navForRoute({ kind: "agentic-tasks" }, "/app/agentic-tasks"), {
    main: "agentic",
    mobile: null,
  });
  assert.deepEqual(navForRoute({ kind: "agentic-task", taskId: "job-1" }, "/app/agentic-tasks/job-1"), {
    main: "agentic",
    mobile: null,
  });
  assert.deepEqual(navForRoute({ kind: "infra" }, "/app/infra"), {
    main: "server",
    mobile: "server",
  });
  assert.deepEqual(navForRoute({ kind: "incident", incidentId: "inc-1" }, "/app/infra/incidents/inc-1"), {
    main: "server",
    mobile: "server",
  });
  assert.deepEqual(navForRoute({ kind: "infra-target", targetId: "t-1" }, "/app/infra/targets/t-1"), {
    main: "server",
    mobile: "server",
  });
});
