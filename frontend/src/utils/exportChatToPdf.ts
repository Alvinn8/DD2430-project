import katexStylesheetUrl from "katex/dist/katex.min.css?url";
import { APP_NAME } from "../config";
import type { Message } from "../types/chat";
import { renderMarkdown } from "./renderMarkdown";

const escapeHtml = (value: string): string =>
  value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

const formatTimestamp = (date: Date): string =>
  date.toLocaleString([], {
    dateStyle: "medium",
    timeStyle: "short",
  });

const imageSource = (source: string): string | null => {
  if (/^data:image\//i.test(source)) return source;

  try {
    const url = new URL(source, document.baseURI);
    return ["http:", "https:", "blob:"].includes(url.protocol)
      ? url.href
      : null;
  } catch {
    return null;
  }
};

const renderImage = (source: string, alt: string): string => {
  const safeSource = imageSource(source);
  if (!safeSource) return "";
  return `<img class="content-image" src="${escapeHtml(safeSource)}" alt="${escapeHtml(alt)}">`;
};

const renderMessage = (message: Message): string => {
  const toolImages = (message.tools ?? [])
    .flatMap((tool) => tool.images ?? [])
    .map((image, index) => renderImage(image, `Plot ${index + 1}`));
  const attachmentImages = (message.attachments ?? [])
    .flatMap((attachment) =>
      attachment.previewUrl
        ? [renderImage(attachment.previewUrl, attachment.name)]
        : [],
    );
  const images = [...toolImages, ...attachmentImages].join("");

  return `<article class="message">
    <header class="message-heading">
      <strong>${message.sender === "user" ? "You" : escapeHtml(APP_NAME)}</strong>
      <time>${escapeHtml(formatTimestamp(message.timestamp))}</time>
    </header>
    ${message.text ? `<div class="markdown-body">${renderMarkdown(message.text)}</div>` : ""}
    ${images ? `<div class="images">${images}</div>` : ""}
  </article>`;
};

const waitForStylesheet = (stylesheet: HTMLLinkElement): Promise<void> => {
  if (stylesheet.sheet) return Promise.resolve();

  return new Promise((resolve, reject) => {
    stylesheet.addEventListener("load", () => resolve(), { once: true });
    stylesheet.addEventListener(
      "error",
      () => reject(new Error("Unable to load KaTeX styles for PDF export.")),
      { once: true },
    );
  });
};

export const exportChatToPdf = async (
  messages: Message[],
  selectedModel: string,
): Promise<void> => {
  const frame = document.createElement("iframe");
  frame.setAttribute("aria-hidden", "true");
  frame.tabIndex = -1;
  frame.style.cssText =
    "position:fixed;left:0;bottom:0;width:1px;height:1px;border:0;opacity:0;pointer-events:none;";
  document.body.append(frame);

  const printDocument = frame.contentDocument;
  const printWindow = frame.contentWindow;
  if (!printDocument || !printWindow) {
    frame.remove();
    throw new Error("Unable to create the PDF print document.");
  }

  const exportedAt = new Date();
  const orderedMessages = [...messages].sort(
    (first, second) =>
      first.timestamp.getTime() - second.timestamp.getTime(),
  );
  const stylesheetHref = new URL(
    katexStylesheetUrl,
    document.baseURI,
  ).href;

  printDocument.open();
  printDocument.write(`<!doctype html>
    <html lang="en">
      <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>${escapeHtml(APP_NAME)} chat export</title>
        <link id="katex-stylesheet" rel="stylesheet" href="${escapeHtml(stylesheetHref)}">
        <style>
          @page { size: auto; margin: 12mm 14mm; }
          * { box-sizing: border-box; }
          body {
            margin: 0;
            color: #1f2937;
            background: #fff;
            font: 14px/1.6 Arial, Helvetica, sans-serif;
            print-color-adjust: exact;
            -webkit-print-color-adjust: exact;
          }
          .document-header {
            margin-bottom: 24px;
            padding-bottom: 14px;
            border-bottom: 2px solid #dbe3ef;
          }
          h1 { margin: 0 0 8px; color: #172033; font-size: 24px; }
          .document-meta { display: flex; flex-wrap: wrap; gap: 6px 20px; color: #52627e; font-size: 12px; }
          .message {
            margin: 0 0 16px;
            padding: 14px 16px;
            border: 1px solid #dce3ed;
            border-radius: 12px;
            background: #fff;
            break-inside: auto;
            page-break-inside: auto;
            -webkit-box-decoration-break: clone;
            box-decoration-break: clone;
          }
          .message-heading { display: flex; justify-content: space-between; gap: 12px; margin-bottom: 9px; color: #26344b; break-inside: avoid; page-break-inside: avoid; }
          .message-heading time { color: #66748a; font-size: 11px; }
          .markdown-body { overflow-wrap: anywhere; color: #1f2937; orphans: 2; widows: 2; }
          .markdown-body > :first-child { margin-top: 0; }
          .markdown-body > :last-child { margin-bottom: 0; }
          .markdown-body p { margin: 0 0 10px; }
          .markdown-body h1, .markdown-body h2, .markdown-body h3,
          .markdown-body h4, .markdown-body h5, .markdown-body h6 { margin: 14px 0 7px; color: #172033; line-height: 1.3; }
          .markdown-body ul, .markdown-body ol { margin: 7px 0 10px; padding-left: 25px; }
          .markdown-body ul { list-style: disc; }
          .markdown-body ol { list-style: decimal; }
          .markdown-body a { color: #2457a6; text-decoration: underline; }
          .markdown-body code {
            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
          }
          .markdown-body code:not(.language-math) {
            padding: 1px 4px;
            border-radius: 4px;
            background: #eef2f7;
            color: #243248;
            font-size: .9em;
          }
          .markdown-body pre {
            max-width: 100%;
            overflow-wrap: anywhere;
            white-space: pre-wrap;
            word-break: break-word;
            padding: 10px 12px;
            border: 1px solid #dce3ed;
            border-radius: 8px;
            background: #f3f5f8;
            color: #1f2937;
            break-inside: auto;
            page-break-inside: auto;
          }
          .markdown-body pre code { padding: 0; background: transparent; }
          .markdown-body blockquote { margin: 10px 0; padding-left: 12px; border-left: 3px solid #cbd5e1; color: #475569; }
          .katex-display { max-width: 100%; overflow-x: auto; overflow-y: hidden; }
          .images { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
          .content-image { display: block; max-width: 100%; max-height: 420px; object-fit: contain; border: 1px solid #dce3ed; border-radius: 8px; break-inside: avoid; page-break-inside: avoid; }
          @media print {
            a { color: #2457a6; }
            .message, .markdown-body pre { break-inside: auto; }
            .content-image { break-inside: avoid; }
          }
        </style>
      </head>
      <body>
        <header class="document-header">
          <h1>${escapeHtml(APP_NAME)} conversation</h1>
          <div class="document-meta">
            <span>Model: ${escapeHtml(selectedModel)}</span>
            <span>Exported: ${escapeHtml(formatTimestamp(exportedAt))}</span>
          </div>
        </header>
        <main>${orderedMessages.map(renderMessage).join("")}</main>
      </body>
    </html>`);
  printDocument.close();

  try {
    const stylesheet = printDocument.getElementById(
      "katex-stylesheet",
    ) as HTMLLinkElement | null;
    if (!stylesheet) {
      throw new Error("KaTeX stylesheet was not added to the PDF document.");
    }
    await waitForStylesheet(stylesheet);
    await Promise.all(
      Array.from(printDocument.images).map((image) =>
        image.decode().catch(() => undefined),
      ),
    );
    await printDocument.fonts.ready;

    const removeFrame = () => frame.remove();
    printWindow.addEventListener("afterprint", removeFrame, { once: true });
    window.setTimeout(removeFrame, 60_000);
    printWindow.focus();
    printWindow.print();
  } catch (error) {
    frame.remove();
    throw error;
  }
};
