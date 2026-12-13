#ifndef MOVER_H
#define MOVER_H

// Include standard libraries:
#include <string>
#include <vector>

// Include RCLCPP and RCLCPP_ACTION:
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"

// Include MoveIt!2:
#include <moveit/move_group_interface/move_group_interface_improved.h>
#include <moveit/planning_scene_interface/planning_scene_interface.h>

// Include the move ROS2 ACTION:
#include "sn_data/action/move.hpp"

// Include the ROS2 MSG messages:
#include "sn_data/msg/joint.hpp"
#include "sn_data/msg/specs.hpp"

struct MoveRSTRUCT {
  std::string RES;
  std::vector<double> JP;
};

MoveRSTRUCT MoveRAction(sn_data::msg::Joint GOAL, std::vector<double> JP, sn_data::msg::Specs SPECIFICATIONS);

#endif /* MOVER_H */