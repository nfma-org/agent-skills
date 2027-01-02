#[derive(Debug, Clone, serde::Deserialize, serde::Serialize)]
pub struct ConversionRequest { pub amount: f64, pub from: String, pub to: String }

#[derive(Debug, Clone, serde::Deserialize)]
pub struct Rate { pub rate: f64 }
