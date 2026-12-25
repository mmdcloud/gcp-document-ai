output "database_id" {
  description = "Fully qualified resource ID of the created Firestore database, or null if create_database is false."
  value       = try(google_firestore_database.this[0].id, null)
}

output "database_name" {
  description = "Effective Firestore database name."
  value       = var.create_database ? google_firestore_database.this[0].name : var.database_id
}

output "database_uid" {
  description = "Server-generated UUID for the Firestore database, if created."
  value       = try(google_firestore_database.this[0].uid, null)
}
