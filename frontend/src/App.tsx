import { Link, NavLink, Route, Routes } from "react-router-dom";
import Home from "./pages/Home";
import Dataset from "./pages/Dataset";
import Run from "./pages/Run";
import Runs from "./pages/Runs";
import Settings from "./pages/Settings";
import Compare from "./pages/Compare";
import Fastq from "./pages/Fastq";
import Comparison from "./pages/Comparison";
import Igv from "./pages/Igv";
import OmicsHome from "./pages/OmicsHome";
import SingleCell from "./pages/SingleCell";
import ScRun from "./pages/ScRun";
import Msi from "./pages/Msi";
import MsiRun from "./pages/MsiRun";
import Rare from "./pages/Rare";
import RareRun from "./pages/RareRun";
import Wgbs from "./pages/Wgbs";
import WgbsRun from "./pages/WgbsRun";
import { CopilotProvider } from "./components/Copilot";

export default function App() {
  return (
    <CopilotProvider>
      <header className="topbar">
        <Link to="/" className="brand"><span className="brand-star" aria-hidden>✦</span> PoleStarAI</Link>
        <nav>
          <NavLink to="/" end>Home</NavLink>
          <NavLink to="/bulk">Bulk RNA-seq</NavLink>
          <NavLink to="/sc">Single-cell</NavLink>
          <NavLink to="/msi">Spatial lipidomics</NavLink>
          <NavLink to="/rare">Rare disease</NavLink>
          <NavLink to="/wgbs">Methylation</NavLink>
          <NavLink to="/runs">My analyses</NavLink>
          <NavLink to="/settings">Settings</NavLink>
        </nav>
      </header>
      <main className="page">
        <Routes>
          <Route path="/" element={<OmicsHome />} />
          <Route path="/bulk" element={<Home />} />
          <Route path="/sc" element={<SingleCell />} />
          <Route path="/sc/:jobId" element={<ScRun />} />
          <Route path="/msi" element={<Msi />} />
          <Route path="/msi/:jobId" element={<MsiRun />} />
          <Route path="/rare" element={<Rare />} />
          <Route path="/rare/:jobId" element={<RareRun />} />
          <Route path="/wgbs" element={<Wgbs />} />
          <Route path="/wgbs/:jobId" element={<WgbsRun />} />
          <Route path="/datasets/:uploadId" element={<Dataset />} />
          <Route path="/fastq" element={<Fastq />} />
          <Route path="/fastq/:jobId" element={<Fastq />} />
          <Route path="/runs" element={<Runs />} />
          <Route path="/runs/:jobId" element={<Run />} />
          <Route path="/runs/:jobId/igv" element={<Igv />} />
          <Route path="/compare" element={<Compare />} />
          <Route path="/compare/:id" element={<Comparison />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="*" element={<p>Page not found. <Link to="/">Go to the start page</Link>.</p>} />
        </Routes>
      </main>
    </CopilotProvider>
  );
}
