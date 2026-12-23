// One request per file, one after another: a single large request would not fit in the Worker's memory.
document.getElementById("upload").addEventListener("submit", async (event) => {
  event.preventDefault();
  const files = [...document.getElementById("files").files];
  const progress = document.getElementById("progress");
  const button = event.target.querySelector("button");
  const report = (text) => {
    const line = document.createElement("li");
    line.textContent = text;
    progress.append(line);
    return line;
  };
  progress.replaceChildren();
  if (files.length > 50) return report("Choose at most 50 files at a time.");
  button.disabled = true;
  let failed = false;
  for (const file of files) {
    const line = report(`${file.name}: uploading…`);
    try {
      if (file.size > 20 * 1024 * 1024) throw new Error("The file is larger than 20 MB.");
      const response = await fetch("/documents", {
        method: "POST",
        headers: { "X-Filename": encodeURIComponent(file.name), "Content-Type": "application/pdf" },
        body: file,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Upload failed.");
      line.textContent = `${file.name}: ${result.new ? "uploaded" : "already here"} `;
      const link = document.createElement("a");
      link.href = result.url;
      link.textContent = "open";
      line.append(link);
      failed ||= !result.new;
    } catch (error) {
      failed = true;
      line.textContent = `${file.name}: ${error.message}`;
    }
  }
  button.disabled = false;
  if (!failed) location.reload(); // otherwise keep the messages on screen
});
