import test from "node:test";
import assert from "node:assert/strict";
import { splitMathSegments } from "../src/mathText.ts";

test("splitMathSegments keeps plain text as a single text segment", () => {
  assert.deepEqual(splitMathSegments("안녕, 수식 없는 응답입니다."), [
    { kind: "text", value: "안녕, 수식 없는 응답입니다." },
  ]);
  assert.deepEqual(splitMathSegments(""), [{ kind: "text", value: "" }]);
});

test("splitMathSegments matches display math first and allows newlines", () => {
  assert.deepEqual(splitMathSegments("$$x^2 + y^2 = z^2$$"), [
    { kind: "display", value: "x^2 + y^2 = z^2" },
  ]);
  assert.deepEqual(splitMathSegments("앞\n$$\n\\zeta(s) = \\sum_{n=1}^{\\infty} n^{-s}\n$$\n뒤"), [
    { kind: "text", value: "앞\n" },
    { kind: "display", value: "\n\\zeta(s) = \\sum_{n=1}^{\\infty} n^{-s}\n" },
    { kind: "text", value: "\n뒤" },
  ]);
});

test("splitMathSegments matches inline math with remark-math spacing rules", () => {
  assert.deepEqual(splitMathSegments("값은 $x^2 + 1$ 입니다."), [
    { kind: "text", value: "값은 " },
    { kind: "inline", value: "x^2 + 1" },
    { kind: "text", value: " 입니다." },
  ]);
  assert.deepEqual(splitMathSegments("$a$"), [{ kind: "inline", value: "a" }]);
  assert.deepEqual(splitMathSegments("$$$a$$"), [
    { kind: "display", value: "$a" },
  ]);
});

test("splitMathSegments rejects currency-like dollar pairs", () => {
  const currency = "가격은 $5 and $10 입니다.";
  assert.deepEqual(splitMathSegments(currency), [
    { kind: "text", value: currency },
  ]);
  assert.deepEqual(splitMathSegments("$5"), [{ kind: "text", value: "$5" }]);
  assert.deepEqual(splitMathSegments("$5$"), [{ kind: "inline", value: "5" }]);
});

test("splitMathSegments treats whitespace-adjacent and multiline dollars as plain text", () => {
  assert.deepEqual(splitMathSegments("$ x$"), [{ kind: "text", value: "$ x$" }]);
  assert.deepEqual(splitMathSegments("$x $"), [{ kind: "text", value: "$x $" }]);
  assert.deepEqual(splitMathSegments("$ x $"), [{ kind: "text", value: "$ x $" }]);
  assert.deepEqual(splitMathSegments("$x\ny$"), [{ kind: "text", value: "$x\ny$" }]);
  assert.deepEqual(splitMathSegments("$x\r\ny$"), [{ kind: "text", value: "$x\r\ny$" }]);
});

test("splitMathSegments keeps empty math, unmatched dollars, and escapes plain", () => {
  assert.deepEqual(splitMathSegments("$$$$"), [{ kind: "text", value: "$$$$" }]);
  assert.deepEqual(splitMathSegments("$$   $$"), [{ kind: "text", value: "$$   $$" }]);
  assert.deepEqual(splitMathSegments("$x"), [{ kind: "text", value: "$x" }]);
  assert.deepEqual(splitMathSegments("$$x"), [{ kind: "text", value: "$$x" }]);
  assert.deepEqual(splitMathSegments("$x$ $y"), [
    { kind: "inline", value: "x" },
    { kind: "text", value: " $y" },
  ]);
});

test("splitMathSegments unescapes dollar escapes into literal text", () => {
  assert.deepEqual(splitMathSegments("가격은 \\$5"), [
    { kind: "text", value: "가격은 $5" },
  ]);
  assert.deepEqual(splitMathSegments("\\$x\\$"), [
    { kind: "text", value: "$x$" },
  ]);
  assert.deepEqual(splitMathSegments("\\$x$y$"), [
    { kind: "text", value: "$x" },
    { kind: "inline", value: "y" },
  ]);
});

test("splitMathSegments preserves order across mixed math and Korean text", () => {
  assert.deepEqual(
    splitMathSegments("앞 $a$ 중간 $$b + c$$ 끝 $d$ 그리고 $ e$"),
    [
      { kind: "text", value: "앞 " },
      { kind: "inline", value: "a" },
      { kind: "text", value: " 중간 " },
      { kind: "display", value: "b + c" },
      { kind: "text", value: " 끝 " },
      { kind: "inline", value: "d" },
      { kind: "text", value: " 그리고 $ e$" },
    ],
  );
});
