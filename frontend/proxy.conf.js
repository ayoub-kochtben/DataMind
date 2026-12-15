// Proxy de développement : redirige /api vers le backend FastAPI.
// Variable API_URL pour changer de cible (par défaut http://localhost:8000).
module.exports = {
  '/api': {
    target: process.env.API_URL || 'http://localhost:8000',
    secure: false,
    changeOrigin: true,
  },
};
