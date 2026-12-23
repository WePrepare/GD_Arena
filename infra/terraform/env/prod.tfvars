env               = "prod"
single_nat        = false
db_instance_class = "db.t4g.medium"
db_multi_az       = true
redis_nodes       = 2
livekit_nodes     = 2
api_min           = 2
panel_min         = 2
panel_max         = 10
# Before a placement drive, for example:
# scheduled_scaling = [{ name = "drive", schedule = "cron(30 8 * * ? *)", minimum = 6 }]
