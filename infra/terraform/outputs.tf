output "app_url" {
  value = "https://app.${var.domain}"
}

output "api_url" {
  value = "https://api.${var.domain}"
}

output "livekit_url" {
  value = module.media.url
}

output "cluster" {
  value = module.services.cluster_name
}
