-- MySQL 8.4 schema for the procurement workbench. Business payloads remain encrypted.

CREATE TABLE IF NOT EXISTS `accounts` (
  `id` VARCHAR(64) NOT NULL,
  `org` VARCHAR(64) NOT NULL,
  `role` VARCHAR(255) NOT NULL,
  `name` VARCHAR(120) NOT NULL,
  `password` VARCHAR(255) NOT NULL,
  `active` BIGINT NOT NULL DEFAULT 1,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `sessions` (
  `token` VARCHAR(64) NOT NULL,
  `account` VARCHAR(64) NULL,
  `expires` BIGINT NOT NULL,
  PRIMARY KEY (`token`),
  CONSTRAINT `fk_sessions_0` FOREIGN KEY (`account`) REFERENCES `accounts` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `routing` (
  `org` VARCHAR(64) NOT NULL,
  `category` VARCHAR(255) NOT NULL,
  `reviewer` VARCHAR(64) NULL,
  PRIMARY KEY (`org`, `category`),
  CONSTRAINT `fk_routing_0` FOREIGN KEY (`reviewer`) REFERENCES `accounts` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `tasks` (
  `seq` BIGINT NOT NULL AUTO_INCREMENT,
  `id` VARCHAR(64) NULL,
  `org` VARCHAR(64) NOT NULL,
  `owner` VARCHAR(64) NOT NULL,
  `idem` VARCHAR(100) NOT NULL,
  `digest` VARCHAR(64) NOT NULL,
  `input` LONGBLOB NOT NULL,
  `state` VARCHAR(24) NOT NULL,
  `run` VARCHAR(64) NOT NULL,
  `updated` VARCHAR(255) NOT NULL,
  `display_number` BIGINT NULL,
  PRIMARY KEY (`seq`),
  KEY `tasks_org` (`org`, `owner`),
  UNIQUE KEY `uq_tasks_1` (`org`, `owner`, `idem`),
  UNIQUE KEY `uq_tasks_2` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `runs` (
  `id` VARCHAR(64) NOT NULL,
  `task` VARCHAR(64) NULL,
  `state` VARCHAR(24) NOT NULL,
  `step` BIGINT NOT NULL,
  `data` LONGBLOB NOT NULL,
  `updated` VARCHAR(255) NOT NULL,
  `lease` VARCHAR(64) NULL,
  `expires` BIGINT NULL,
  PRIMARY KEY (`id`),
  KEY `runs_work` (`state`, `expires`, `updated`),
  CONSTRAINT `fk_runs_0` FOREIGN KEY (`task`) REFERENCES `tasks` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `reports` (
  `task` VARCHAR(64) NOT NULL,
  `version` BIGINT NOT NULL,
  `run` VARCHAR(64) NULL,
  `state` VARCHAR(24) NOT NULL,
  `data` LONGBLOB NOT NULL,
  PRIMARY KEY (`task`, `version`),
  UNIQUE KEY `uq_reports_1` (`run`),
  CONSTRAINT `fk_reports_0` FOREIGN KEY (`run`) REFERENCES `runs` (`id`),
  CONSTRAINT `fk_reports_1` FOREIGN KEY (`task`) REFERENCES `tasks` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `reviews` (
  `id` VARCHAR(64) NOT NULL,
  `task` VARCHAR(64) NULL,
  `version` BIGINT NULL,
  `assignee` VARCHAR(64) NULL,
  `state` VARCHAR(24) NOT NULL,
  `data` LONGBLOB NOT NULL,
  `pending_task` VARCHAR(64) GENERATED ALWAYS AS (CASE WHEN `state`='pending' THEN `task` ELSE NULL END) STORED,
  PRIMARY KEY (`id`),
  UNIQUE KEY `only_pending` (`pending_task`),
  UNIQUE KEY `uq_reviews_1` (`task`, `version`),
  CONSTRAINT `fk_reviews_0` FOREIGN KEY (`task`, `version`) REFERENCES `reports` (`task`, `version`),
  CONSTRAINT `fk_reviews_1` FOREIGN KEY (`assignee`) REFERENCES `accounts` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `approval_config` (
  `org` VARCHAR(64) NOT NULL,
  `stage` VARCHAR(24) NOT NULL,
  `scope` VARCHAR(64) NOT NULL,
  `assignee` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`org`, `stage`, `scope`),
  CONSTRAINT `fk_approval_config_0` FOREIGN KEY (`assignee`) REFERENCES `accounts` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `approval_steps` (
  `task` VARCHAR(64) NOT NULL,
  `version` BIGINT NOT NULL,
  `stage` VARCHAR(24) NOT NULL,
  `assignee` VARCHAR(64) NULL,
  `state` VARCHAR(24) NOT NULL,
  `actor` VARCHAR(64) NULL,
  `decided_at` VARCHAR(255) NULL,
  `note` LONGBLOB NULL,
  `reminded_at` BIGINT NULL,
  `deadline_at` BIGINT NULL,
  PRIMARY KEY (`task`, `version`, `stage`),
  KEY `approval_assignee` (`assignee`, `state`, `task`, `version`),
  KEY `approval_deadline` (`state`, `deadline_at`),
  CONSTRAINT `fk_approval_steps_0` FOREIGN KEY (`task`, `version`) REFERENCES `reports` (`task`, `version`),
  CONSTRAINT `fk_approval_steps_1` FOREIGN KEY (`assignee`) REFERENCES `accounts` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `procurement_progress` (
  `task` VARCHAR(64) NOT NULL,
  `status` VARCHAR(24) NOT NULL,
  `updated` VARCHAR(255) NOT NULL,
  PRIMARY KEY (`task`),
  CONSTRAINT `fk_procurement_progress_0` FOREIGN KEY (`task`) REFERENCES `tasks` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `procurement_events` (
  `seq` BIGINT NOT NULL AUTO_INCREMENT,
  `task` VARCHAR(64) NOT NULL,
  `kind` VARCHAR(24) NOT NULL,
  `actor` VARCHAR(64) NULL,
  `at` VARCHAR(255) NOT NULL,
  `subject` BIGINT NULL,
  `data` LONGBLOB NOT NULL,
  PRIMARY KEY (`seq`),
  KEY `procurement_events_task` (`task`, `seq`),
  CONSTRAINT `fk_procurement_events_0` FOREIGN KEY (`subject`) REFERENCES `procurement_events` (`seq`),
  CONSTRAINT `fk_procurement_events_1` FOREIGN KEY (`actor`) REFERENCES `accounts` (`id`),
  CONSTRAINT `fk_procurement_events_2` FOREIGN KEY (`task`) REFERENCES `tasks` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `procurement_orders` (
  `task` VARCHAR(64) NOT NULL,
  `assignee` VARCHAR(64) NULL,
  `revision` BIGINT NOT NULL,
  `data` LONGBLOB NOT NULL,
  PRIMARY KEY (`task`),
  CONSTRAINT `fk_procurement_orders_0` FOREIGN KEY (`assignee`) REFERENCES `accounts` (`id`),
  CONSTRAINT `fk_procurement_orders_1` FOREIGN KEY (`task`) REFERENCES `tasks` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `procurement_requests` (
  `task` VARCHAR(64) NOT NULL,
  `actor` VARCHAR(64) NOT NULL,
  `idem` VARCHAR(100) NOT NULL,
  `signature` VARCHAR(64) NOT NULL,
  `event` BIGINT NOT NULL,
  PRIMARY KEY (`task`, `actor`, `idem`),
  CONSTRAINT `fk_procurement_requests_0` FOREIGN KEY (`event`) REFERENCES `procurement_events` (`seq`),
  CONSTRAINT `fk_procurement_requests_1` FOREIGN KEY (`actor`) REFERENCES `accounts` (`id`),
  CONSTRAINT `fk_procurement_requests_2` FOREIGN KEY (`task`) REFERENCES `tasks` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `knowledge` (
  `org` VARCHAR(64) NOT NULL,
  `id` VARCHAR(128) NOT NULL,
  `rev` BIGINT NOT NULL,
  `active` BIGINT NOT NULL,
  `data` LONGBLOB NOT NULL,
  PRIMARY KEY (`org`, `id`, `rev`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `knowledge_removals` (
  `org` VARCHAR(64) NOT NULL,
  `id` VARCHAR(128) NOT NULL,
  `removed_at` VARCHAR(255) NOT NULL,
  PRIMARY KEY (`org`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `knowledge_category_removals` (
  `org` VARCHAR(64) NOT NULL,
  `id` VARCHAR(64) NOT NULL,
  `removed_at` VARCHAR(255) NOT NULL,
  PRIMARY KEY (`org`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `knowledge_categories` (
  `org` VARCHAR(64) NOT NULL,
  `id` VARCHAR(64) NOT NULL,
  `name` VARCHAR(40) COLLATE utf8mb4_unicode_ci NOT NULL,
  `group_name` VARCHAR(255) NOT NULL DEFAULT '',
  PRIMARY KEY (`org`, `id`),
  UNIQUE KEY `uq_knowledge_categories_0` (`org`, `name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `vectors` (
  `org` VARCHAR(64) NOT NULL,
  `id` VARCHAR(128) NOT NULL,
  `rev` BIGINT NOT NULL,
  `model` VARCHAR(192) NOT NULL,
  `data` LONGBLOB NOT NULL,
  PRIMARY KEY (`org`, `id`, `rev`, `model`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `outbox` (
  `id` VARCHAR(255) NOT NULL,
  `recipient` VARCHAR(64) NOT NULL,
  `org` VARCHAR(64) NOT NULL,
  `data` LONGBLOB NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `inbox` (
  `id` VARCHAR(255) NOT NULL,
  `recipient` VARCHAR(64) NOT NULL,
  `org` VARCHAR(64) NOT NULL,
  `data` LONGBLOB NOT NULL,
  `read_at` VARCHAR(255) NULL,
  PRIMARY KEY (`id`),
  KEY `inbox_user` (`recipient`, `org`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `personal_removals` (
  `org` VARCHAR(64) NOT NULL,
  `account` VARCHAR(64) NOT NULL,
  `kind` VARCHAR(24) NOT NULL,
  `record_id` VARCHAR(255) NOT NULL,
  `removed_at` VARCHAR(255) NOT NULL,
  PRIMARY KEY (`org`, `account`, `kind`, `record_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `audit` (
  `seq` BIGINT NOT NULL AUTO_INCREMENT,
  `at` VARCHAR(255) NULL,
  `actor` VARCHAR(64) NULL,
  `org` VARCHAR(64) NULL,
  `action` TEXT NULL,
  `target` TEXT NULL,
  `data` LONGBLOB NULL,
  PRIMARY KEY (`seq`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `login_attempts` (
  `throttle` VARCHAR(64) NOT NULL,
  `started` BIGINT NULL,
  `attempts` BIGINT NULL,
  PRIMARY KEY (`throttle`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
