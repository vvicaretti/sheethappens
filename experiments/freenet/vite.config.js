import react from "@vitejs/plugin-react";
import { defineConfig, searchForWorkspaceRoot } from "vite";

export default defineConfig({
  plugins: [react()],
  resolve: { dedupe: ["react", "react-dom", "@stringsync/mdom", "@stringsync/vexml"] },
  server: { fs: { allow: [searchForWorkspaceRoot(process.cwd()), "../.."] } },
});
