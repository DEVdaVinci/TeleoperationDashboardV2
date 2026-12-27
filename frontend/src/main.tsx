import React, {useEffect, useState} from "react"
import {createRoot} from "react-dom/client"
import "bootstrap/dist/css/bootstrap.min.css"

function App() {
  const [status, setStatus] = useState("Checking database")
  useEffect(() => {
    fetch("/api/health/").then(r => r.json())
      .then(info => setStatus("PostgreSQL " + info.database))
      .catch(() => setStatus("Service offline"))
  }, [])
  return <main className="container p-5 text-light">
    <h1>Relay · SO-101</h1>
    <p>{status}</p>
  </main>
}

createRoot(document.getElementById("root")!).render(<App />)
