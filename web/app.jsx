const { useMemo, useState } = React;

function toInputDate(date) {
  return date.toISOString().slice(0, 10);
}

const COMMIT_BRANCH_OPTIONS = ["main", "master", "staging"];

function App() {
  const today = useMemo(() => new Date(), []);
  const initialStart = useMemo(() => {
    const d = new Date();
    d.setDate(d.getDate() - 30);
    return toInputDate(d);
  }, []);
  const initialEnd = useMemo(() => toInputDate(today), [today]);

  const [org, setOrg] = useState("Instivo");
  const [repo, setRepo] = useState("");
  const [user, setUser] = useState("");
  const [start, setStart] = useState(initialStart);
  const [end, setEnd] = useState(initialEnd);
  const [kind, setKind] = useState("prs");
  const [commitMode, setCommitMode] = useState("author");
  const [commitBranches, setCommitBranches] = useState([]);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const kindLabel = useMemo(() => {
    const labels = {
      prs: "PRs",
      commits: "Commits",
      reviews: "Reviews",
      comments: "Comentários",
    };
    return labels[kind] || "PRs";
  }, [kind]);

  const total = useMemo(
    () => rows.reduce((acc, item) => acc + item.count, 0),
    [rows]
  );
  const isUserFilterActive = useMemo(() => user.trim().length > 0, [user]);

  function exportCsv() {
    if (!rows.length) {
      return;
    }
    const header = isUserFilterActive ? "repositorio,valor" : "usuario,valor";
    const lines = rows.map((item) => `${item.user},${item.count}`);
    const csv = [header, ...lines].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    const safeKind = kind || "prs";
    const filename = `relatorio-${safeKind}-${start || "inicio"}-${
      end || "fim"
    }.csv`;
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }

  async function fetchCounts() {
    if (!start || !end) {
      setError("Informe as datas de inicio e fim.");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({ start, end });
      if (repo.trim()) {
        params.set("repo", repo.trim());
      } else if (org.trim()) {
        params.set("org", org.trim());
      }
      if (user.trim()) {
        params.set("user", user.trim());
      }
      if (kind === "commits") {
        params.set("commit_mode", commitMode);
        if (commitMode === "committer" && commitBranches.length) {
          params.set("commit_branches", commitBranches.join(","));
        }
      }
      const endpointMap = {
        prs: "/api/prs",
        commits: "/api/commits",
        reviews: "/api/reviews",
        comments: "/api/comments",
      };
      const endpoint = endpointMap[kind] || "/api/prs";
      const response = await fetch(`${endpoint}?${params.toString()}`);
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || "Falha ao buscar dados.");
      }
      const entries = Object.entries(payload.counts || {}).map(
        ([user, count]) => ({ user, count })
      );
      entries.sort((a, b) => b.count - a.count);
      setRows(entries);
    } catch (err) {
      setError(err.message);
      setRows([]);
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="shell">
      <header>
        <div>
          <h1 className="title">Instivo dedo duro X9</h1>
          <p className="subtitle">
            Contagem de coisas por usuario em repositorios privados.
          </p>
        </div>
        <div className="badge">GitHub API</div>
      </header>

      <section className="grid">
        <div className="field">
          <label>Tipo</label>
          <select value={kind} onChange={(event) => setKind(event.target.value)}>
            <option value="prs">PRs criados</option>
            <option value="commits">Commits</option>
            <option value="reviews">Reviews</option>
            <option value="comments">Comentários</option>
          </select>
        </div>
        {kind === "commits" && (
          <div className="field">
            <label>Contar commits por</label>
            <select
              value={commitMode}
              onChange={(event) => setCommitMode(event.target.value)}
            >
              <option value="author">Author</option>
              <option value="committer">Committer</option>
            </select>
          </div>
        )}
        {kind === "commits" && (
          <div className="field">
            <label>Branches (commits)</label>
            <select
              multiple
              value={commitBranches}
              disabled={commitMode === "author"}
              onChange={(event) => {
                const selected = Array.from(
                  event.target.selectedOptions,
                  (option) => option.value
                );
                setCommitBranches(selected);
              }}
            >
              {COMMIT_BRANCH_OPTIONS.map((branch) => (
                <option key={branch} value={branch}>
                  {branch}
                </option>
              ))}
            </select>
            <div className="hint">
              {commitMode === "author"
                ? "Author usa Search API e ignora branches."
                : "Vazio = todas as branches"}
            </div>
            <div className="branch-actions">
              <button
                className="branch-action"
                type="button"
                disabled={commitMode === "author"}
                onClick={() => setCommitBranches([...COMMIT_BRANCH_OPTIONS])}
              >
                Selecionar tudo
              </button>
              <button
                className="branch-action"
                type="button"
                disabled={commitMode === "author"}
                onClick={() => setCommitBranches([])}
              >
                Nenhuma
              </button>
            </div>
          </div>
        )}
        <div className="field">
          <label>Organizacao</label>
          <input
            value={org}
            onChange={(event) => setOrg(event.target.value)}
            placeholder="Instivo"
            disabled={Boolean(repo.trim())}
          />
        </div>
        <div className="field">
          <label>Repositorio (opcional)</label>
          <input
            value={repo}
            onChange={(event) => setRepo(event.target.value)}
            placeholder="Instivo/nome-do-repo"
          />
        </div>
        <div className="field">
          <label>Usuario (opcional)</label>
          <input
            value={user}
            onChange={(event) => setUser(event.target.value)}
            placeholder="login-do-usuario"
          />
        </div>
        <div className="grid-break" aria-hidden="true"></div>
        <div className="field">
          <label>Inicio</label>
          <input
            type="date"
            value={start}
            onChange={(event) => setStart(event.target.value)}
          />
        </div>
        <div className="field">
          <label>Fim</label>
          <input
            type="date"
            value={end}
            onChange={(event) => setEnd(event.target.value)}
          />
        </div>
      </section>

      <div className="actions">
        <button onClick={fetchCounts} disabled={loading}>
          {loading ? "Buscando..." : "Corre bebê"}
        </button>
        <button
          className="secondary"
          onClick={() => {
            setRepo("");
            setOrg("Instivo");
            setUser("");
            setCommitMode("author");
            setCommitBranches([]);
            setStart(initialStart);
            setEnd(initialEnd);
            setRows([]);
            setError("");
          }}
          type="button"
        >
          Limpar filtros
        </button>
        <button
          className="secondary"
          onClick={exportCsv}
          disabled={loading || rows.length === 0}
          type="button"
        >
          CSV
        </button>
      </div>

      <section className="content">
        <div className="panel">
          <h3>
            {isUserFilterActive
              ? "Lista por repositorio"
              : "Lista por usuario"}{" "}
            ({kindLabel})
          </h3>
          {error && <div className="error">{error}</div>}
          {!error && rows.length === 0 && !loading && (
            <div className="empty">
              Nenhum dado carregado. Selecione o periodo e clique em buscar.
            </div>
          )}
          <div className="list">
            {rows.map((item, index) => (
              <div
                key={item.user}
                className="list-item"
                style={{ animationDelay: `${index * 40}ms` }}
              >
                <span>{item.user}</span>
                <code>{item.count}</code>
              </div>
            ))}
          </div>
        </div>

        <div className="panel summary">
          <h3>Resumo do periodo</h3>
          <div className="stat">
            <span>Total de {kindLabel}</span>
            <strong>{total}</strong>
          </div>
          <div className="stat">
            <span>{isUserFilterActive ? "Repositorios" : "Usuarios ativos"}</span>
            <strong>{rows.length}</strong>
          </div>
          <div className="stat">
            <span>Intervalo</span>
            <strong>
              {start || "--"} → {end || "--"}
            </strong>
          </div>
        </div>
      </section>

      <div className="footer">
        Dica: repositorio preenchido ignora a organizacao. Comentarios referem-se
        aos comentarios de PR (issue comments). Token lido do .env pelo servidor.
      </div>
    </div>
  );
}

const root = ReactDOM.createRoot(document.getElementById("root"));
root.render(<App />);
