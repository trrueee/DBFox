import { contextBridge, ipcRenderer } from "electron";
import { DESKTOP_CHANNELS } from "../shared/desktopContract";

// No Engine, filesystem, navigation or credentials are exposed to page scripts.
contextBridge.exposeInMainWorld("dbfoxPreview", Object.freeze({
  submit(text: unknown) {
    if (typeof text !== "string" || !text.trim() || text.length > 4000) throw new Error("反馈必须是 4000 字符以内的文本");
    ipcRenderer.send(DESKTOP_CHANNELS.browserFeedback, text);
  },
}));
