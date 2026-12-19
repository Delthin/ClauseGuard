"use strict";
importScripts("fflate.js");
const skip =
  /(^|\/)(\.|__MACOSX\/|__pycache__\/|node_modules\/|vendor\/|dist\/|build\/|coverage\/|venv\/|env\/|target\/|id_rsa$|id_ed25519$|service-account\.json$)|(?:secret|credential|private[-_]key)[^/]*$|\.(?:key|p12|pem|pfx|lock|zip|jar|woff2?|png|jpe?g|webp|gif|pdf|mp[34]|mov|exe|so|dylib|bin|o|a|dll|class|ico|pyc)$|\.min\.(?:js|css)$|package-lock\.json$/i;
onmessage = async ({ data: { files, zip, fileLimit } }) => {
  const result = [],
    skipped = [],
    names = new Set();
  let size = 0,
    expanded = 0;
  function allow(path, bytes) {
    if (path.endsWith("/")) return false;
    if (
      !path ||
      skip.test(path) ||
      path.includes("\\") ||
      path.startsWith("/") ||
      path === "standard.json" ||
      path.split("/").length > 32 ||
      path.trim() !== path
    ) {
      skipped.push(path);
      return false;
    }
    if (bytes > fileLimit) {
      skipped.push(path + " · 超过 2 MiB");
      return false;
    }
    if ((expanded += bytes) > 192 * 1048576 || names.size >= 40000)
      throw Error(
        "请按模块选择目录，浏览器展开的文本超过 192 MiB 或 4 万个文件。",
      );
    if (names.has(path)) throw Error("重名文件：" + path);
    names.add(path);
    return true;
  }
  function add(path, bytes) {
    try {
      if (bytes.includes(0)) throw Error();
      const content = new TextDecoder("utf-8", {
        fatal: true,
        ignoreBOM: true,
      }).decode(bytes);
      result.push({ path, content, bytes: bytes.length, selected: true });
      size += bytes.length;
    } catch {
      skipped.push(path + " · 非 UTF-8 文本");
    }
  }
  try {
    if (zip) {
      if (files[0].size > 256 * 1048576)
        throw Error("请直接选择项目目录，ZIP 超过 256 MiB。");
      const entries = fflate.unzipSync(
        new Uint8Array(await files[0].arrayBuffer()),
        { filter: (f) => allow(f.name, f.originalSize) },
      );
      for (const [p, b] of Object.entries(entries)) add(p, b);
      const first = result[0]?.path.split("/")[0] + "/";
      if (result.every((f) => f.path.startsWith(first)))
        for (const f of result) f.path = f.path.slice(first.length);
    } else
      for (const f of files) {
        const p = f.webkitRelativePath
          ? f.webkitRelativePath.split("/").slice(1).join("/")
          : f.name;
        if (allow(p, f.size)) add(p, new Uint8Array(await f.arrayBuffer()));
      }
    postMessage({ result, skipped, size });
  } catch (e) {
    postMessage({ error: e.message || "无法读取文件" });
  }
};
