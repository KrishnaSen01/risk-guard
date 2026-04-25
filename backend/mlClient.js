/**
 * mlClient.js — Node.js HTTP client for the Python ML microservice
 * ─────────────────────────────────────────────────────────────────
 * Calls POST http://localhost:6000/predict and returns the fraud
 * prediction result.  Fails gracefully so the rule-based engine
 * continues working even if the Python service is down.
 *
 * Usage (from transactionController.js or riskEngine.js):
 *
 *   const { getMLPrediction } = require('./mlClient');
 *   const mlResult = await getMLPrediction(txn);
 *   // { prediction, label, probability, risk_score }  OR  null on failure
 */

const http = require('http');

const ML_SERVICE_HOST = process.env.ML_HOST || 'localhost';
const ML_SERVICE_PORT = parseInt(process.env.ML_PORT || '6000', 10);
const ML_TIMEOUT_MS   = 2000; // give the Python service 2 s max

/**
 * Map a simulator transaction to the PaySim feature set.
 *
 * The simulator fires transactions with arbitrary amounts and user IDs.
 * We synthesise the PaySim balance fields from what we have, so the
 * XGBoost model always receives a complete feature vector.
 *
 * In a real system these fields would come directly from the ledger.
 *
 * @param {object} txn - Enriched transaction from the simulator / REST body
 * @returns {object}   - PaySim-compatible feature dict
 */
function buildMLPayload(txn) {
  // Map device / location clues to a PaySim transaction type
  let type = 'PAYMENT';
  if (txn.device_id && txn.device_id.toLowerCase().includes('tor'))  type = 'TRANSFER';
  else if (txn.device_id && txn.device_id.toLowerCase().includes('vpn')) type = 'CASH_OUT';
  else if (txn.amount > 10000)  type = 'TRANSFER';
  else if (txn.failedCount > 2) type = 'CASH_OUT';

  const amount       = txn.amount || 0;
  const oldBalOrg    = txn.oldbalanceOrg  !== undefined ? txn.oldbalanceOrg  : amount * 1.2;
  const newBalOrig   = txn.newbalanceOrig !== undefined ? txn.newbalanceOrig : Math.max(0, oldBalOrg - amount);
  const oldBalDest   = txn.oldbalanceDest !== undefined ? txn.oldbalanceDest : 0;
  const newBalDest   = txn.newbalanceDest !== undefined ? txn.newbalanceDest : oldBalDest + amount;

  // 'step' in PaySim is the simulation hour (1–744).  Map to hour-of-day (1–24).
  const step = txn.step !== undefined
    ? txn.step
    : (new Date(txn.timestamp || Date.now()).getHours() || 1);

  return {
    step,
    type,
    amount,
    oldbalanceOrg : oldBalOrg,
    newbalanceOrig: newBalOrig,
    oldbalanceDest: oldBalDest,
    newbalanceDest: newBalDest,
  };
}

/**
 * POST the transaction to the Python ML service and return its prediction.
 *
 * @param {object} txn - Transaction object (simulator or REST body)
 * @returns {Promise<object|null>}
 *   Resolves to { prediction, label, probability, risk_score } on success,
 *   or null if the service is unreachable / returns an error.
 */
function getMLPrediction(txn) {
  return new Promise((resolve) => {
    const payload = buildMLPayload(txn);
    const body    = JSON.stringify(payload);

    const options = {
      hostname: ML_SERVICE_HOST,
      port    : ML_SERVICE_PORT,
      path    : '/predict',
      method  : 'POST',
      headers : {
        'Content-Type'  : 'application/json',
        'Content-Length': Buffer.byteLength(body),
      },
      timeout: ML_TIMEOUT_MS,
    };

    const req = http.request(options, (res) => {
      let raw = '';
      res.on('data', (chunk) => (raw += chunk));
      res.on('end', () => {
        try {
          const data = JSON.parse(raw);
          if (res.statusCode === 200 && data.prediction !== undefined) {
            resolve(data);
          } else {
            console.warn('[MLClient] Non-200 response from ML service:', data);
            resolve(null);
          }
        } catch {
          console.warn('[MLClient] Could not parse ML service response');
          resolve(null);
        }
      });
    });

    req.on('timeout', () => {
      req.destroy();
      console.warn('[MLClient] ML service request timed out');
      resolve(null);
    });

    req.on('error', (err) => {
      if (err.code !== 'ECONNREFUSED') {
        console.warn('[MLClient] ML service error:', err.message);
      }
      resolve(null); // graceful degradation
    });

    req.write(body);
    req.end();
  });
}

module.exports = { getMLPrediction, buildMLPayload };
