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
import webBail from "./texts/web/web-bail.txt?raw";
import webCommaSeparatedTokens from "./texts/web/web-comma-separated-tokens.txt?raw";
import webDebug from "./texts/web/web-debug.txt?raw";
import webDecodeNamedCharacterReference from "./texts/web/web-decode-named-character-reference.txt?raw";
import webDequal from "./texts/web/web-dequal.txt?raw";
import webDevlop from "./texts/web/web-devlop.txt?raw";
import webEscapeStringRegexp from "./texts/web/web-escape-string-regexp.txt?raw";
import webEstreeUtilIsIdentifierName from "./texts/web/web-estree-util-is-identifier-name.txt?raw";
import webExtend from "./texts/web/web-extend.txt?raw";
import webHighlightJs from "./texts/web/web-highlight-js.txt?raw";
import webHtmlUrlAttributes from "./texts/web/web-html-url-attributes.txt?raw";
import webInlineStyleParser from "./texts/web/web-inline-style-parser.txt?raw";
import webLongestStreak from "./texts/web/web-longest-streak.txt?raw";
import webMdastUtilPhrasing from "./texts/web/web-mdast-util-phrasing.txt?raw";
import webMermaidJsCore from "./texts/web/web-mermaid-js-core.txt?raw";
import webMicromarkExtensionGfmFootnote from "./texts/web/web-micromark-extension-gfm-footnote.txt?raw";
import webMs from "./texts/web/web-ms.txt?raw";
import webParseEntities from "./texts/web/web-parse-entities.txt?raw";
import webReactMarkdown from "./texts/web/web-react-markdown.txt?raw";
import webRemarkParse from "./texts/web/web-remark-parse.txt?raw";
import webStyleToObject from "./texts/web/web-style-to-object.txt?raw";
import webTrough from "./texts/web/web-trough.txt?raw";
import webTypesDebug from "./texts/web/web-types-debug.txt?raw";
import webUngapStructuredClone from "./texts/web/web-ungap-structured-clone.txt?raw";
import webUnified from "./texts/web/web-unified.txt?raw";
import webUnistUtilIs from "./texts/web/web-unist-util-is.txt?raw";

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
  "web-bail": webBail,
  "web-comma-separated-tokens": webCommaSeparatedTokens,
  "web-debug": webDebug,
  "web-decode-named-character-reference": webDecodeNamedCharacterReference,
  "web-dequal": webDequal,
  "web-devlop": webDevlop,
  "web-escape-string-regexp": webEscapeStringRegexp,
  "web-estree-util-is-identifier-name": webEstreeUtilIsIdentifierName,
  "web-extend": webExtend,
  "web-highlight-js": webHighlightJs,
  "web-html-url-attributes": webHtmlUrlAttributes,
  "web-inline-style-parser": webInlineStyleParser,
  "web-longest-streak": webLongestStreak,
  "web-mdast-util-phrasing": webMdastUtilPhrasing,
  "web-mermaid-js-core": webMermaidJsCore,
  "web-micromark-extension-gfm-footnote": webMicromarkExtensionGfmFootnote,
  "web-ms": webMs,
  "web-parse-entities": webParseEntities,
  "web-react-markdown": webReactMarkdown,
  "web-remark-parse": webRemarkParse,
  "web-style-to-object": webStyleToObject,
  "web-trough": webTrough,
  "web-types-debug": webTypesDebug,
  "web-ungap-structured-clone": webUngapStructuredClone,
  "web-unified": webUnified,
  "web-unist-util-is": webUnistUtilIs,
  ...SERVER_LICENSE_TEXTS,
});
