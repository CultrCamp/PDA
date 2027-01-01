import { SERVER_LICENSE_TEXTS } from "./serverTexts.ts";
import agpl3 from "./texts/agpl-3.0.txt?raw";
import apache2 from "./texts/apache-2.0.txt?raw";
import mitCommander from "./texts/mit-commander.txt?raw";
import mitKatex from "./texts/mit-katex.txt?raw";
import mitPinyinPro from "./texts/mit-pinyin-pro.txt?raw";
import mitReact from "./texts/mit-react.txt?raw";
import mitReactDom from "./texts/mit-react-dom.txt?raw";
import mitScheduler from "./texts/mit-scheduler.txt?raw";

export const LICENSE_TEXTS: Readonly<Record<string, string>> = Object.freeze({
  "agpl-3.0": agpl3,
  "apache-2.0": apache2,
  "mit-commander": mitCommander,
  "mit-katex": mitKatex,
  "mit-pinyin-pro": mitPinyinPro,
  "mit-react": mitReact,
  "mit-react-dom": mitReactDom,
  "mit-scheduler": mitScheduler,
  ...SERVER_LICENSE_TEXTS,
});
