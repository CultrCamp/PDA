import { SERVER_LICENSE_TEXTS } from "./serverTexts.ts";
import agpl3 from "./texts/agpl-3.0.txt?raw";
import apache2 from "./texts/apache-2.0.txt?raw";
import mitCommander from "./texts/mit-commander.txt?raw";
import mitKatex from "./texts/mit-katex.txt?raw";
import mitPinyinPro from "./texts/mit-pinyin-pro.txt?raw";
import mitReact from "./texts/mit-react.txt?raw";
import mitReactDom from "./texts/mit-react-dom.txt?raw";
import mitScheduler from "./texts/mit-scheduler.txt?raw";
import modelBaekSundeok from "./texts/models/model-baek-sundeok.txt?raw";
import modelHanakaHaru from "./texts/models/model-hanaka-haru.txt?raw";
import modelIruka from "./texts/models/model-iruka.txt?raw";
import mitCatppuccin from "./texts/schemes/mit-catppuccin.txt?raw";
import mitDayOfSeoul from "./texts/schemes/mit-day-of-seoul.txt?raw";
import mitFlexoki from "./texts/schemes/mit-flexoki.txt?raw";
import mitKanagawa from "./texts/schemes/mit-kanagawa.txt?raw";
import mitRosePine from "./texts/schemes/mit-rose-pine.txt?raw";

export const LICENSE_TEXTS: Readonly<Record<string, string>> = Object.freeze({
  "agpl-3.0": agpl3,
  "apache-2.0": apache2,
  "mit-catppuccin": mitCatppuccin,
  "mit-commander": mitCommander,
  "mit-day-of-seoul": mitDayOfSeoul,
  "mit-flexoki": mitFlexoki,
  "mit-kanagawa": mitKanagawa,
  "mit-katex": mitKatex,
  "mit-pinyin-pro": mitPinyinPro,
  "mit-react": mitReact,
  "mit-react-dom": mitReactDom,
  "mit-rose-pine": mitRosePine,
  "mit-scheduler": mitScheduler,
  "model-baek-sundeok": modelBaekSundeok,
  "model-hanaka-haru": modelHanakaHaru,
  "model-iruka": modelIruka,
  ...SERVER_LICENSE_TEXTS,
});
