function syncChatScroll() {
  const chatStream = document.getElementById("chat-stream");
  if (chatStream) {
    chatStream.scrollTop = chatStream.scrollHeight;
  }
}

function escapeHtml(value) {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function setupDirectoryPicker() {
  const picker = document.getElementById("directory-picker");
  const directoryList = document.getElementById("directory-list");
  const currentPath = document.getElementById("current-directory-path");
  const form = document.getElementById("directory-form");
  const submitButton = document.getElementById("directory-submit");
  const selectedPathInput = document.getElementById("directory-selected-path");
  const createFolderForm = document.getElementById("create-folder-form");
  const createFolderPathInput = document.getElementById("create-folder-path");
  const createFolderNameInput = document.getElementById("create-folder-name");
  const createFolderSubmit = document.getElementById("create-folder-submit");
  const directoryNotice = document.getElementById("directory-notice");

  if (!picker || !directoryList || !currentPath || !form || !submitButton) {
    return;
  }

  let selectedPath = picker.dataset.currentPath || currentPath.textContent.trim();

  const syncSelectedPath = (path) => {
    selectedPath = path;
    if (selectedPathInput) {
      selectedPathInput.value = path;
    }
    if (createFolderPathInput) {
      createFolderPathInput.value = path;
    }
  };

  const showDirectoryNotice = (message, level = "info") => {
    if (!directoryNotice) {
      return;
    }
    directoryNotice.textContent = message || "";
    directoryNotice.className = `directory-notice is-visible is-${level}`;
  };

  const clearDirectoryNotice = () => {
    if (!directoryNotice) {
      return;
    }
    directoryNotice.textContent = "";
    directoryNotice.className = "directory-notice";
  };

  const renderDirectories = (payload) => {
    currentPath.textContent = payload.path;
    syncSelectedPath(payload.path);
    const rows = [];

    if (payload.parent_path && payload.parent_path !== payload.path) {
      rows.push(`
        <a class="directory-row directory-row-parent" href="/directories?path=${encodeURIComponent(payload.parent_path)}" data-directory-path="${escapeHtml(payload.parent_path)}">
          <span class="folder-icon">UP</span>
          <span class="directory-label">Go up one level</span>
        </a>
      `);
    }

    for (const folder of payload.folders) {
      rows.push(`
        <div class="directory-row directory-card">
          <a class="directory-main" href="/directories?path=${encodeURIComponent(folder.path)}" data-directory-path="${escapeHtml(folder.path)}">
            <span class="folder-icon">DIR</span>
            <span class="directory-text">
              <strong>${escapeHtml(folder.name)}</strong>
              <span>${escapeHtml(folder.path)}</span>
            </span>
          </a>
          <form class="delete-folder-form" method="post" action="/delete_folder">
            <input type="hidden" name="path" value="${escapeHtml(folder.path)}">
            <button class="danger-button directory-delete-button" type="submit" data-delete-path="${escapeHtml(folder.path)}" data-folder-name="${escapeHtml(folder.name)}">Delete</button>
          </form>
        </div>
      `);
    }

    directoryList.innerHTML = rows.length
      ? rows.join("")
      : '<div class="empty-state">No folders found in this location.</div>';
  };

  directoryList.addEventListener("click", async (event) => {
    const deleteButton = event.target.closest("[data-delete-path]");
    if (deleteButton) {
      event.preventDefault();
      const targetPath = deleteButton.dataset.deletePath;
      const folderName = deleteButton.dataset.folderName || "this folder";
      if (!window.confirm(`Delete ${folderName}?`)) {
        return;
      }

      try {
        const response = await fetch("/api/delete_folder", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ path: targetPath }),
        });

        if (!response.ok) {
          const payload = await response.json().catch(() => ({}));
          throw new Error(payload.error || "Could not delete folder");
        }

        const refresh = await fetch(`/api/directories?path=${encodeURIComponent(selectedPath)}`);
        if (!refresh.ok) {
          throw new Error("Could not refresh directory");
        }
        const payload = await refresh.json();
        renderDirectories(payload);
        showDirectoryNotice(`Folder "${folderName}" deleted.`, "success");
      } catch (error) {
        showDirectoryNotice(error.message || "Could not delete folder.", "error");
      }
      return;
    }

    const link = event.target.closest("[data-directory-path]");
    if (!link) {
      return;
    }

    event.preventDefault();
    const nextPath = link.dataset.directoryPath;

    try {
      const response = await fetch(`/api/directories?path=${encodeURIComponent(nextPath)}`);
      if (!response.ok) {
        throw new Error("Could not load directory");
      }

      const payload = await response.json();
      renderDirectories(payload);
      clearDirectoryNotice();
      window.history.replaceState({}, "", `/directories?path=${encodeURIComponent(payload.path)}`);
    } catch (error) {
      window.location.href = link.href;
    }
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submitButton.disabled = true;
    submitButton.textContent = "Opening...";

    try {
      const response = await fetch("/api/set_directory", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ directory: selectedPath }),
      });

      if (!response.ok) {
        throw new Error("Could not set directory");
      }

      window.location.href = "/chat";
    } catch (error) {
      submitButton.disabled = false;
      submitButton.textContent = "Use This Directory";
      form.submit();
    }
  });

  if (createFolderForm && createFolderNameInput && createFolderSubmit) {
    createFolderForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const folderName = createFolderNameInput.value.trim();
      if (!folderName) {
        return;
      }

      createFolderSubmit.setAttribute("aria-busy", "true");

      try {
        const response = await fetch("/api/create_folder", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            path: selectedPath,
            folder_name: folderName,
          }),
        });

      if (!response.ok) {
          const payload = await response.json().catch(() => ({}));
          throw new Error(payload.error || "Could not create folder");
      }

      createFolderNameInput.value = "";
      const refresh = await fetch(`/api/directories?path=${encodeURIComponent(selectedPath)}`);
      if (!refresh.ok) {
        throw new Error("Could not refresh directory");
      }
      const payload = await refresh.json();
      renderDirectories(payload);
      showDirectoryNotice(`Folder "${folderName}" created.`, "success");
    } catch (error) {
        showDirectoryNotice(error.message || "Could not create folder.", "error");
      } finally {
        createFolderSubmit.removeAttribute("aria-busy");
      }
    });
  }

  syncSelectedPath(selectedPath);
}

function setupLiveTerminal() {
  const chatApp = document.getElementById("chat-app");
  const terminalOutput = document.getElementById("terminal-output");
  const terminalFallback = document.getElementById("terminal-fallback");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const chatStatus = document.getElementById("chat-status");
  const chatSubmit = document.getElementById("chat-submit");
  const endChatButton = document.getElementById("end-chat-button");

  if (!chatApp || !terminalOutput || !chatForm || !chatInput || !chatStatus || !chatSubmit) {
    return;
  }

  let renderedOutput = terminalOutput.dataset.terminalOutput || terminalFallback?.textContent || "";
  let term = null;
  let useFallback = false;

  const renderFallback = (nextOutput) => {
    renderedOutput = nextOutput || "";
    if (terminalFallback) {
      terminalFallback.textContent = renderedOutput;
    }
    terminalOutput.scrollTop = terminalOutput.scrollHeight;
  };

  if (typeof Terminal !== "function") {
    useFallback = true;
    renderFallback(renderedOutput);
    chatStatus.textContent = "Terminal fallback mode active";
  } else {
    term = new Terminal({
      convertEol: false,
      cursorBlink: true,
      fontFamily: '"IBM Plex Mono", monospace',
      fontSize: 14,
      theme: {
        background: "#020617",
        foreground: "#e2e8f0",
      },
      allowProposedApi: false,
    });
    term.open(terminalOutput);
    if (terminalFallback) {
      terminalFallback.style.display = "none";
    }
    term.write(renderedOutput);
  }

  const renderSnapshot = (nextOutput) => {
    const normalized = nextOutput || "";
    if (normalized === renderedOutput) {
      return;
    }
    if (useFallback || !term) {
      renderFallback(normalized);
      return;
    }
    renderedOutput = normalized;
    term.reset();
    term.write(renderedOutput);
  };

  const pollTerminal = async () => {
    try {
      const response = await fetch("/api/chat", { cache: "no-store" });
      if (!response.ok) {
        return;
      }
      const payload = await response.json();
      if (payload.output !== undefined) {
        renderSnapshot(payload.output);
      }
      if (payload.running === false) {
        chatStatus.textContent = "Codex session is not running";
        chatSubmit.disabled = true;
        chatInput.disabled = true;
        if (endChatButton) {
          endChatButton.disabled = true;
        }
      }
    } catch (error) {
      // Keep silent here; websocket and manual refresh are the fallback UX.
    }
  };

  if (chatApp.dataset.running !== "true") {
    pollTerminal();
    return;
  }

  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(`${protocol}//${window.location.host}/ws/codex`);
  let socketConnected = false;

  pollTerminal();
  const pollInterval = window.setInterval(() => {
    if (!socketConnected) {
      pollTerminal();
    }
  }, 1500);

  socket.addEventListener("open", () => {
    socketConnected = true;
    chatStatus.textContent = "Connected to the running Codex terminal session";
  });

  socket.addEventListener("message", (event) => {
    const payload = JSON.parse(event.data);
    if (payload.type === "snapshot") {
      renderSnapshot(payload.output || "");
      return;
    }

    if (payload.type === "output") {
      const chunk = payload.data || "";
      if (useFallback || !term) {
        renderFallback(renderedOutput + chunk);
        return;
      }
      renderedOutput += chunk;
      term.write(chunk);
      return;
    }

    if (payload.type === "status") {
      chatStatus.textContent = payload.error || (payload.running ? "Connected" : "Codex session stopped");
      if (payload.running === false) {
        chatSubmit.disabled = true;
        chatInput.disabled = true;
        if (endChatButton) {
          endChatButton.disabled = true;
        }
      }
    }
  });

  socket.addEventListener("close", () => {
    socketConnected = false;
    chatStatus.textContent = "Terminal connection closed";
  });

  socket.addEventListener("error", () => {
    socketConnected = false;
    chatStatus.textContent = "Live stream unavailable, using terminal polling";
  });

  chatForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = chatInput.value.trim();
    if (!message) {
      return;
    }
    if (socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "line", data: message }));
      chatInput.value = "";
      return;
    }

    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ message }),
      });
      if (!response.ok) {
        throw new Error("Chat request failed");
      }
      chatInput.value = "";
      await pollTerminal();
    } catch (error) {
      chatStatus.textContent = "Could not send prompt to Codex";
    }
  });

  if (endChatButton) {
    endChatButton.addEventListener("click", async () => {
      endChatButton.disabled = true;
      chatStatus.textContent = "Ending Codex session...";

      try {
        if (socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: "stop" }));
        }

        const response = await fetch("/stop_codex", {
          method: "POST",
        });

        if (!response.ok) {
          throw new Error("Could not stop Codex");
        }

        chatSubmit.disabled = true;
        chatInput.disabled = true;
        window.location.href = "/";
      } catch (error) {
        chatStatus.textContent = "Could not end the Codex session";
        endChatButton.disabled = false;
      }
    });
  }

  window.addEventListener("beforeunload", () => {
    window.clearInterval(pollInterval);
  });
}

function setupEditor() {
  const fileTree = document.getElementById("file-tree");
  const textarea = document.getElementById("editor-textarea");
  const code = document.getElementById("editor-highlight");
  const saveButton = document.getElementById("save-button");
  const selectedPathInput = document.getElementById("selected-path");
  const saveStatus = document.getElementById("save-status");
  const editorRoot = document.querySelector("[data-editor-root]");
  const fileLabel = document.getElementById("editor-file-label");
  const editorApp = document.getElementById("editor-app");
  const sidebarToggle = document.getElementById("editor-toggle-nav");

  if (!textarea || !code || !saveButton || !selectedPathInput || !saveStatus || !editorRoot || !fileLabel) {
    return;
  }

  const applyHighlight = () => {
    code.textContent = textarea.value.length ? textarea.value : " ";
    code.className = `language-${editorRoot.dataset.language || "plaintext"}`;
    hljs.highlightElement(code);
  };

  const markSelectedFile = (path) => {
    document.querySelectorAll(".tree-file.selected").forEach((node) => {
      node.classList.remove("selected");
    });
    const selectedLink = document.querySelector(`.tree-file[data-file-path="${CSS.escape(path)}"]`);
    if (selectedLink) {
      selectedLink.classList.add("selected");
    }
  };

  const syncSidebarState = (expanded) => {
    if (!editorApp || !sidebarToggle) {
      return;
    }
    editorApp.classList.toggle("sidebar-expanded", expanded);
    sidebarToggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    sidebarToggle.textContent = expanded ? "Hide Files" : "Files";
  };

  if (sidebarToggle && editorApp) {
    sidebarToggle.addEventListener("click", () => {
      syncSidebarState(!editorApp.classList.contains("sidebar-expanded"));
    });
  }

  textarea.addEventListener("input", applyHighlight);
  textarea.addEventListener("scroll", () => {
    code.parentElement.scrollTop = textarea.scrollTop;
    code.parentElement.scrollLeft = textarea.scrollLeft;
  });

  if (fileTree) {
    fileTree.addEventListener("click", async (event) => {
      const link = event.target.closest(".tree-file[data-file-path]");
      if (!link) {
        return;
      }

      event.preventDefault();
      const filePath = link.dataset.filePath;
      saveStatus.textContent = "Loading file...";

      try {
        const response = await fetch(`/api/file?path=${encodeURIComponent(filePath)}`);
        if (!response.ok) {
          throw new Error("File load failed");
        }

        const payload = await response.json();
        selectedPathInput.value = payload.path;
        fileLabel.textContent = payload.path;
        editorRoot.dataset.language = payload.language || "plaintext";
        textarea.value = payload.content || "";
        textarea.disabled = false;
        saveButton.disabled = false;
        markSelectedFile(payload.path);
        applyHighlight();
        saveStatus.textContent = "";
        if (window.innerWidth <= 920) {
          syncSidebarState(false);
        }
        window.history.replaceState({}, "", `/editor?path=${encodeURIComponent(payload.path)}`);
      } catch (error) {
        window.location.href = link.href;
      }
    });
  }

  saveButton.addEventListener("click", async () => {
    const path = selectedPathInput.value;
    if (!path) {
      return;
    }

    saveStatus.textContent = "Saving...";
    try {
      const response = await fetch("/api/save_file", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          path,
          content: textarea.value,
        }),
      });

      if (!response.ok) {
        throw new Error("Save failed");
      }

      saveStatus.textContent = "Saved successfully.";
    } catch (error) {
      saveStatus.textContent = "Could not save this file.";
    }
  });

  applyHighlight();
  syncSidebarState(false);
}

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("pre code").forEach((block) => {
    hljs.highlightElement(block);
  });
  setupDirectoryPicker();
  setupLiveTerminal();
  setupEditor();
});
