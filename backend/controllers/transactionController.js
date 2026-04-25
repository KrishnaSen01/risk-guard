/**
 * controllers/transactionController.js
 *
 * Handles POST /api/transaction
 * - Validates the payload (via middleware)
 * - Loads user profile from store
 * - Calls rule-based risk engine  (synchronous)
 * - Calls XGBoost ML service      (async, graceful fallback)
 * - Blends both scores into a final composite
 * - Persists result
 * - Emits Socket.IO events
 */

const { v4: uuidv4 } = require('uuid');
const calculateRisk = require('../riskEngine');
const store = require('../store');
const { getMLPrediction } = require('../mlClient');

// Score blending weights (must sum to 1.0)
// When ML service is unavailable, rule score is used at 100 %.
const ML_WEIGHT   = 0.60;  // XGBoost model contribution
const RULE_WEIGHT = 0.40;  // Rule-engine contribution

const ALERT_THRESHOLD = 70; // risk score above which a txn is flagged

/**
 * Process a new transaction.
 * io is injected via closure from server.js through req.app.get('io')
 */
async function processTransaction(req, res) {
  try {
    const txn = {
      txn_id: uuidv4(),
      ...req.body,
      receivedAt: Date.now(),
    };

    // Get or create user profile
    const userProfile = store.getUser(txn.user_id);

    // ── Run rule engine + ML service in parallel ──────────────────────────
    const [ruleRisk, mlResult] = await Promise.all([
      Promise.resolve(calculateRisk(txn, userProfile)),
      getMLPrediction(txn),
    ]);

    // ── Blend scores ──────────────────────────────────────────────────────
    let finalScore;
    let mlMeta;

    if (mlResult) {
      // Weighted blend: 60 % ML + 40 % rules
      finalScore = Math.min(
        100,
        Math.round(mlResult.risk_score * ML_WEIGHT + ruleRisk.score * RULE_WEIGHT)
      );
      mlMeta = {
        available   : true,
        prediction  : mlResult.prediction,   // 0 | 1
        label       : mlResult.label,         // 'FRAUD' | 'LEGITIMATE'
        probability : mlResult.probability,   // 0.0 – 1.0
        mlRiskScore : mlResult.risk_score,    // 0 – 100
        ruleScore   : ruleRisk.score,
        blendWeights: { ml: ML_WEIGHT, rules: RULE_WEIGHT },
      };
    } else {
      // ML service unavailable — fall back to rule score only
      finalScore = ruleRisk.score;
      mlMeta = { available: false, ruleScore: ruleRisk.score };
    }

    // Patch the risk object with the blended score (keep all rule metadata)
    const risk = {
      ...ruleRisk,
      score: finalScore,
      level: finalScore >= 70 ? 'HIGH' : finalScore >= 40 ? 'MEDIUM' : 'LOW',
      ml   : mlMeta,
    };

    // ── Build enriched transaction ─────────────────────────────────────────
    const enriched = {
      ...txn,
      risk,
      flagged: risk.score >= ALERT_THRESHOLD,
    };

    // Persist to store
    store.addTransaction(enriched);
    store.updateUser(txn.user_id, txn, risk);

    // Flag as alert if high risk
    if (enriched.flagged) {
      store.addAlert(enriched);
    }

    // Emit real-time events via Socket.IO
    const io = req.app.get('io');
    if (io) {
      io.emit('risk_update', enriched);
      if (enriched.flagged) {
        io.emit('new_alert', enriched);
      }
    }

    return res.status(201).json({ success: true, data: enriched });
  } catch (err) {
    console.error('[TransactionController] Error:', err);
    return res.status(500).json({ success: false, error: 'Internal server error' });
  }
}

module.exports = { processTransaction };
