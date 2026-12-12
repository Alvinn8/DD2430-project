import DOMPurify from "dompurify";
import MarkdownIt from "markdown-it";
import markdownItKatex from "@iktakahiro/markdown-it-katex";

const markdown = new MarkdownIt({
  breaks: true,
  linkify: true,
}).use(markdownItKatex);

export const renderMarkdown = (content: string): string =>
  DOMPurify.sanitize(markdown.render(content), {
    ADD_TAGS: [
      "math",
      "annotation",
      "semantics",
      "mrow",
      "mi",
      "mo",
      "mn",
      "msup",
      "msubsup",
      "mfrac",
      "msqrt",
      "mstyle",
      "merror",
      "mpadded",
      "mphantom",
      "maligngroup",
      "malignmark",
    ],
    ADD_ATTR: ["display", "mathvariant", "href", "class"],
  });
