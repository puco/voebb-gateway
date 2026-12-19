import { PersistQueryClientProvider } from "@tanstack/react-query-persist-client";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { CACHE_BUSTER, persister, queryClient } from "./app/query";
import { router } from "./app/router";
import { applyTheme, storedTheme } from "./app/theme";
import { registerMutations } from "./api/mutations";
import "./styles/app.css";

applyTheme(storedTheme());
registerMutations(queryClient);

// offline: the saved app shell and covers (public/sw.js, scope /app/); not in `npm run dev`
if (import.meta.env.PROD && "serviceWorker" in navigator && window.isSecureContext)
  navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" }).catch(() => {});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <PersistQueryClientProvider
      client={queryClient}
      persistOptions={{ persister, buster: CACHE_BUSTER, maxAge: 7 * 24 * 60 * 60_000 }}
      onSuccess={() => queryClient.resumePausedMutations()}
    >
      <RouterProvider router={router} />
    </PersistQueryClientProvider>
  </StrictMode>,
);
