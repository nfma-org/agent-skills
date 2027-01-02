use ratebook_app::{LookupError, RateLookup};
use ratebook_domain::Rate;

pub struct Http { pub client: reqwest::Client, pub base: String, pub key: String }

impl RateLookup for Http {
    async fn rate(&self, from: &str, to: &str) -> Result<Rate, LookupError> {
        let response = self.client.get(format!("{}/v1/rate?from={from}&to={to}", self.base))
            .bearer_auth(&self.key).send().await.map_err(|_| LookupError::Other)?;
        if response.status() == 429 { return Err(LookupError::RateLimited); }
        response.json::<Rate>().await.map_err(|_| LookupError::Other)
    }
}
