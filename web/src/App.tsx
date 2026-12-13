import { useEffect } from "react";
import { connect } from "./api";
import { Home } from "./components/Home";
import { SettingsDialog } from "./components/SettingsDialog";
import { Workspace } from "./components/Workspace";
import { useApp } from "./store";

export function App() {
  const app = useApp((state) => state.app);
  const project = useApp((state) => state.project);
  const dialog = useApp((state) => state.dialog);
  const toasts = useApp((state) => state.toasts);

  useEffect(() => {
    const { loadApp, onEvent, openProject } = useApp.getState();
    void loadApp();
    // after a reconnect, catch up on whatever happened while the stream was down
    return connect(onEvent, () => {
      void loadApp();
      const open = useApp.getState().project;
      if (open) void openProject(open.id);
    });
  }, []);

  if (!app) return <div className="empty" style={{ paddingTop: 120 }}>正在启动…</div>;
  return (
    <>
      {project ? <Workspace /> : <Home />}
      {dialog === "settings" && <SettingsDialog />}
      <div className="toasts">
        {toasts.map((toast) => (
          <div key={toast.id} className={`toast ${toast.kind}`} onClick={() => useApp.getState().dismissToast(toast.id)}>
            {toast.text}
          </div>
        ))}
      </div>
    </>
  );
}
