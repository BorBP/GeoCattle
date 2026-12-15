import React from 'react';
import ReactDOM from 'react-dom/client';
import 'leaflet/dist/leaflet.css';
import './styles.css';
import App from './App';
import { demoMode, DemoSession } from './Demo';

ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>{demoMode ? <DemoSession><App /></DemoSession> : <App />}</React.StrictMode>);
